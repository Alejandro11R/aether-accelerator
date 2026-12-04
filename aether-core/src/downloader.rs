use crate::{filename, segment::Segment};
use anyhow::{anyhow, bail, ensure, Context, Result};
use futures_util::{stream, TryStreamExt};
use reqwest::header::{ACCEPT_RANGES, CONTENT_LENGTH, CONTENT_RANGE, RANGE};
use reqwest::{Client, Response, StatusCode};
use std::future::Future;
use std::io::{ErrorKind, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};
use tokio::fs::File;
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use tokio::sync::Mutex;

const MAX_RETRIES: u32 = 5;

struct Metadata {
    total_size: u64,
    supports_range: bool,
    filename: String,
}

pub struct Downloader {
    url: String,
    output_dir: PathBuf,
    connections: usize,
    client: Client,
}

impl Downloader {
    pub fn new(url: String, output_dir: PathBuf, connections: usize) -> Result<Self> {
        let client = Client::builder()
            .connect_timeout(Duration::from_secs(15))
            .read_timeout(Duration::from_secs(30))
            .retry(reqwest::retry::never())
            .user_agent(concat!(
                "Aether/",
                env!("CARGO_PKG_VERSION"),
                " (Rust Core Engine)"
            ))
            .build()
            .context("No se pudo configurar el cliente HTTP")?;

        Ok(Self {
            url,
            output_dir,
            connections: connections.clamp(1, 32),
            client,
        })
    }

    async fn probe(&self) -> Result<Metadata> {
        let head = match self.client.head(&self.url).send().await {
            Ok(response) if response.status().is_success() => Some(response),
            Ok(response)
                if matches!(
                    response.status(),
                    StatusCode::METHOD_NOT_ALLOWED | StatusCode::NOT_IMPLEMENTED
                ) || transient_status(response.status()) =>
            {
                None
            }
            Ok(response) => bail!("HEAD respondió HTTP {}", response.status()),
            Err(error) if error.is_connect() || error.is_builder() => return Err(error.into()),
            Err(error) if error.is_timeout() || error.is_request() => None,
            Err(error) => return Err(error.into()),
        };

        let mut size = head.as_ref().and_then(|response| {
            response
                .headers()
                .get(CONTENT_LENGTH)?
                .to_str()
                .ok()?
                .parse()
                .ok()
        });
        let mut supports_range = head
            .as_ref()
            .and_then(|response| response.headers().get(ACCEPT_RANGES))
            .and_then(|value| value.to_str().ok())
            .is_some_and(|value| value.trim().eq_ignore_ascii_case("bytes"));

        let mut name = head
            .as_ref()
            .and_then(|response| filename::from_headers(response.headers()));
        let mut fallback = head
            .as_ref()
            .and_then(|response| filename::from_url(response.url()));

        if size != Some(0) && (size.is_none() || !supports_range) {
            let response = retry(|| async {
                let response = self
                    .client
                    .get(&self.url)
                    .header(RANGE, "bytes=0-0")
                    .send()
                    .await?;
                if response.status() == StatusCode::RANGE_NOT_SATISFIABLE
                    && response
                        .headers()
                        .get(CONTENT_RANGE)
                        .is_some_and(|value| value == "bytes */0")
                {
                    return Ok(response);
                }
                successful(response)
            })
            .await
            .context("Falló el sondeo GET con Range")?;

            supports_range = response.status() == StatusCode::PARTIAL_CONTENT;
            size = if supports_range {
                let (start, end, total) = parse_content_range(&response)
                    .context("Content-Range inválido en el sondeo")?;
                ensure!(
                    start == 0 && end == 0 && total != Some(0),
                    "Rango inesperado en el sondeo"
                );
                total.or(size)
            } else if response.status() == StatusCode::RANGE_NOT_SATISFIABLE {
                Some(0)
            } else {
                response.content_length()
            };
            name = filename::from_headers(response.headers()).or(name);
            fallback = filename::from_url(response.url());
        }

        Ok(Metadata {
            total_size: size.unwrap_or(0),
            supports_range,
            filename: name
                .or(fallback)
                .unwrap_or_else(|| "download.bin".to_owned()),
        })
    }

    pub async fn download(&self) -> Result<PathBuf> {
        let meta = self.probe().await.context("Error al sondear la URL")?;
        tokio::fs::create_dir_all(&self.output_dir).await?;

        let output_path = self.output_dir.join(&meta.filename);
        let connections = if meta.supports_range && meta.total_size > 0 {
            (self.connections as u64).min(meta.total_size) as usize
        } else {
            1
        };
        println!("\n⚡ \x1b[1;36mAETHER RUST CORE\x1b[0m — Concurrencia Pura");
        println!("📁 Archivo: \x1b[1;32m{}\x1b[0m", meta.filename);
        println!(
            "📊 Tamaño:  \x1b[1;33m{:.2} MB\x1b[0m",
            meta.total_size as f64 / 1_048_576.0
        );
        println!(
            "🧵 Hilos:   \x1b[1;35m{connections}\x1b[0m (Range: {})",
            meta.supports_range
        );

        let (temp_path, file) = temporary_file(&self.output_dir).await?;
        let file = Mutex::new(file);
        let result = self.transfer(&file, meta.total_size, connections).await;
        let mut file = file.into_inner();
        let result = match result {
            Ok(()) => file.flush().await.context("Error al guardar la descarga"),
            Err(error) => Err(error),
        };
        drop(file.into_std().await);

        // Renaming replaces a destination symlink itself and keeps failed downloads unpublished.
        let result = match result {
            Ok(()) => tokio::fs::rename(&temp_path, &output_path)
                .await
                .with_context(|| {
                    format!("Error al publicar la descarga en {}", output_path.display())
                }),
            Err(error) => Err(error),
        };
        if result.is_err() {
            let _ = tokio::fs::remove_file(&temp_path).await;
        }
        result?;

        println!(
            "\n\x1b[1;32m✔ Descarga completada con éxito en:\x1b[0m {:?}",
            output_path
        );
        Ok(output_path)
    }

    async fn transfer(&self, file: &Mutex<File>, total: u64, connections: usize) -> Result<()> {
        let counter = AtomicU64::new(0);
        if connections == 1 {
            return self.single_stream_download(file, &counter).await;
        }

        file.lock().await.set_len(total).await?;
        let chunk_size = total / connections as u64;
        let segments = (0..connections as u64).map(|index| {
            let start = index * chunk_size;
            let next = if index + 1 == connections as u64 {
                total
            } else {
                start + chunk_size
            };
            Segment::new(start, next - 1)
        });
        let workers = stream::iter(segments.map(Ok))
            .try_for_each_concurrent(connections, |segment| {
                self.worker(file, segment, total, &counter)
            });
        tokio::select! {
            result = workers => result,
            () = monitor_progress(&counter, total) => unreachable!(),
        }
    }

    async fn worker(
        &self,
        file: &Mutex<File>,
        segment: Segment,
        total: u64,
        counter: &AtomicU64,
    ) -> Result<()> {
        let start = segment.start;
        let end = segment.end;
        let range = format!("bytes={start}-{end}");
        retry(|| async {
            let response = successful(
                self.client
                    .get(&self.url)
                    .header(RANGE, &range)
                    .send()
                    .await?,
            )?;
            if response.status() != StatusCode::PARTIAL_CONTENT {
                return Err(AttemptError::Fatal(anyhow!(
                    "Se esperaba HTTP 206 Partial Content y se recibió HTTP {}",
                    response.status()
                )));
            }
            match parse_content_range(&response) {
                Some((first, last, size))
                    if first == start && last == end && size.unwrap_or(total) == total => {}
                _ => {
                    return Err(AttemptError::Fatal(anyhow!(
                        "Content-Range inválido para {range}"
                    )))
                }
            }

            write_body(
                response,
                file,
                start,
                Some(segment.remaining_bytes()),
                counter,
            )
            .await
        })
        .await
        .with_context(|| format!("Falló la descarga del rango {range}"))
    }

    async fn single_stream_download(&self, file: &Mutex<File>, counter: &AtomicU64) -> Result<()> {
        retry(|| async {
            let response = successful(self.client.get(&self.url).send().await?)?;
            if response.status() == StatusCode::PARTIAL_CONTENT {
                return Err(AttemptError::Fatal(anyhow!(
                    "HTTP 206 inesperado en la descarga lineal"
                )));
            }

            let length = response.content_length();
            file.lock().await.set_len(0).await?;
            write_body(response, file, 0, length, counter).await
        })
        .await
        .context("Falló la descarga lineal")
    }
}

fn parse_content_range(response: &Response) -> Option<(u64, u64, Option<u64>)> {
    let header = response.headers().get(CONTENT_RANGE)?.to_str().ok()?;
    let (unit, value) = header.split_once(' ')?;
    if !unit.eq_ignore_ascii_case("bytes") {
        return None;
    }
    let (range, size) = value.split_once('/')?;
    let (start, end) = range.split_once('-')?;
    let size = if size == "*" {
        None
    } else {
        Some(size.parse().ok()?)
    };
    Some((start.parse().ok()?, end.parse().ok()?, size))
}

enum AttemptError {
    Retry(anyhow::Error),
    Fatal(anyhow::Error),
}

fn transient_status(status: StatusCode) -> bool {
    status.is_server_error()
        || matches!(
            status,
            StatusCode::TOO_MANY_REQUESTS | StatusCode::REQUEST_TIMEOUT
        )
}

impl From<reqwest::Error> for AttemptError {
    fn from(error: reqwest::Error) -> Self {
        if error.status().is_some_and(transient_status)
            || error.is_timeout()
            || error.is_connect()
            || error.is_request()
        {
            Self::Retry(error.into())
        } else {
            Self::Fatal(error.into())
        }
    }
}

impl From<std::io::Error> for AttemptError {
    fn from(error: std::io::Error) -> Self {
        Self::Fatal(error.into())
    }
}

fn successful(response: Response) -> Result<Response, AttemptError> {
    let response = response.error_for_status()?;
    if !response.status().is_success() {
        return Err(AttemptError::Fatal(anyhow!(
            "Respuesta HTTP inesperada: {}",
            response.status()
        )));
    }
    Ok(response)
}

async fn retry<T, F, Fut>(mut attempt: F) -> Result<T>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, AttemptError>>,
{
    let mut retries = 0;
    loop {
        match attempt().await {
            Ok(value) => return Ok(value),
            Err(AttemptError::Fatal(error)) => return Err(error),
            Err(AttemptError::Retry(error)) if retries == MAX_RETRIES => {
                return Err(error).context(format!("Se agotaron {MAX_RETRIES} reintentos"));
            }
            Err(AttemptError::Retry(_)) => {
                tokio::time::sleep(Duration::from_millis(100) * 2_u32.pow(retries)).await;
                retries += 1;
            }
        }
    }
}

async fn write_body(
    mut response: Response,
    file: &Mutex<File>,
    start: u64,
    expected: Option<u64>,
    counter: &AtomicU64,
) -> Result<(), AttemptError> {
    let mut written = 0;
    let result = async {
        while let Some(chunk) = response.chunk().await.map_err(|error| {
            AttemptError::Retry(anyhow::Error::from(error).context("Error al leer el cuerpo HTTP"))
        })? {
            let length = chunk.len() as u64;
            if let Some(expected) = expected.filter(|&expected| length > expected - written) {
                return Err(AttemptError::Fatal(anyhow!(
                    "El cuerpo HTTP excede la longitud esperada de {expected} bytes"
                )));
            }

            // The shared handle has one cursor, so seek and write under the same lock.
            let mut file = file.lock().await;
            file.seek(SeekFrom::Start(start + written)).await?;
            file.write_all(&chunk).await?;
            written += length;
            counter.fetch_add(length, Ordering::Relaxed);
        }

        if let Some(expected) = expected.filter(|&expected| written != expected) {
            return Err(AttemptError::Retry(anyhow!(
                "Cuerpo HTTP truncado: se recibieron {written} de {expected} bytes"
            )));
        }
        Ok(())
    }
    .await;
    if result.is_err() {
        counter.fetch_sub(written, Ordering::Relaxed);
    }
    result
}

async fn temporary_file(directory: &Path) -> Result<(PathBuf, File)> {
    static NEXT_ID: AtomicU64 = AtomicU64::new(0);
    loop {
        let id = NEXT_ID.fetch_add(1, Ordering::Relaxed);
        let path = directory.join(format!(".aether-{}-{id}.part", std::process::id()));
        match File::options()
            .write(true)
            .create_new(true)
            .open(&path)
            .await
        {
            Ok(file) => return Ok((path, file)),
            Err(error) if error.kind() == ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error).context("Error al abrir el archivo temporal"),
        }
    }
}

async fn monitor_progress(counter: &AtomicU64, total: u64) {
    let mut last_bytes = 0_u64;
    let mut last_time = Instant::now();
    let mut progress = Segment::new(0, total - 1);
    loop {
        tokio::time::sleep(Duration::from_millis(500)).await;
        progress.current = counter.load(Ordering::Relaxed);
        let now = Instant::now();
        let speed = progress.current.saturating_sub(last_bytes) as f64
            / (now - last_time).as_secs_f64()
            / 1_048_576.0;
        print!(
            "\r🚀 Velocidad: \x1b[1;32m{speed:.2} MB/s\x1b[0m | Progreso: \x1b[1;36m{:.1}%\x1b[0m ({:.1}/{:.1} MB)    ",
            progress.progress_pct(),
            progress.current as f64 / 1_048_576.0,
            total as f64 / 1_048_576.0
        );
        let _ = std::io::stdout().flush();
        last_bytes = progress.current;
        last_time = now;
    }
}
