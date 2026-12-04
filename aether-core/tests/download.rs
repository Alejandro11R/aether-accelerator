use std::io::{self, ErrorKind};
use std::path::PathBuf;
use std::process::Output;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, TcpStream};
use tokio::process::Command;
use tokio::task::JoinHandle;

const PAYLOAD: &[u8] = b"\x00\xffaether\x00\x80!";

#[derive(Clone, Debug)]
struct Request {
    method: String,
    range: Option<String>,
}

struct Response {
    status: &'static str,
    headers: Vec<(&'static str, String)>,
    body: Vec<u8>,
    declared_length: usize,
}

impl Response {
    fn new(status: &'static str, body: &[u8]) -> Self {
        Self {
            status,
            headers: Vec::new(),
            body: body.to_vec(),
            declared_length: body.len(),
        }
    }

    fn header(mut self, name: &'static str, value: impl Into<String>) -> Self {
        self.headers.push((name, value.into()));
        self
    }

    fn declared_length(mut self, length: usize) -> Self {
        self.declared_length = length;
        self
    }
}

struct Server {
    url: String,
    requests: Arc<Mutex<Vec<Request>>>,
    task: JoinHandle<io::Result<()>>,
}

impl Server {
    async fn start(
        respond: impl Fn(&Request, &[Request]) -> Response + Send + Sync + 'static,
    ) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let requests = Arc::new(Mutex::new(Vec::new()));
        let received = Arc::clone(&requests);
        let respond = Arc::new(respond);
        let task = tokio::spawn(async move {
            loop {
                let (socket, _) = listener.accept().await?;
                let received = Arc::clone(&received);
                let respond = Arc::clone(&respond);
                tokio::spawn(async move {
                    let _ = serve(socket, |request| {
                        let mut received = received.lock().unwrap();
                        received.push(request);
                        respond(received.last().unwrap(), &received)
                    })
                    .await;
                });
            }
        });
        Self {
            url: format!("http://{addr}/file.bin"),
            requests,
            task,
        }
    }

    fn cli(&self, connections: usize) -> Command {
        let mut cli = Command::new(env!("CARGO_BIN_EXE_aether-core"));
        cli.kill_on_drop(true)
            .env("NO_PROXY", "*")
            .env("no_proxy", "*")
            .args([&self.url, "--connections", &connections.to_string()]);
        cli
    }

    async fn download(&self, directory: &TempDir, connections: usize) -> Output {
        run(self.cli(connections).arg("--output").arg(&directory.0)).await
    }

    fn count(&self, method: &str, range: Option<&str>) -> usize {
        self.requests
            .lock()
            .unwrap()
            .iter()
            .filter(|request| request.method == method && request.range.as_deref() == range)
            .count()
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.task.abort();
    }
}

async fn serve(socket: TcpStream, respond: impl FnOnce(Request) -> Response) -> io::Result<()> {
    let mut socket = BufReader::new(socket);
    let mut line = String::new();
    if socket.read_line(&mut line).await? == 0 {
        return Ok(());
    }
    let method = line
        .split_whitespace()
        .next()
        .unwrap_or_default()
        .to_owned();
    let mut range = None;
    loop {
        line.clear();
        if socket.read_line(&mut line).await? == 0 || line == "\r\n" {
            break;
        }
        if let Some((name, value)) = line.split_once(':') {
            if name.eq_ignore_ascii_case("Range") {
                range = Some(value.trim().to_owned());
            }
        }
    }

    let head = method == "HEAD";
    let response = respond(Request { method, range });
    let mut headers = format!(
        "HTTP/1.1 {}\r\nContent-Length: {}\r\nConnection: close\r\n",
        response.status, response.declared_length
    );
    for (name, value) in response.headers {
        headers.push_str(&format!("{name}: {value}\r\n"));
    }
    headers.push_str("\r\n");
    let socket = socket.get_mut();
    socket.write_all(headers.as_bytes()).await?;
    if !head {
        socket.write_all(&response.body).await?;
    }
    socket.shutdown().await
}

struct TempDir(PathBuf);

impl TempDir {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        loop {
            let path = std::env::temp_dir().join(format!(
                "aether-core-test-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            match std::fs::create_dir(&path) {
                Ok(()) => return Self(path),
                Err(error) if error.kind() == ErrorKind::AlreadyExists => {}
                Err(error) => panic!("could not create test directory: {error}"),
            }
        }
    }

    fn read(&self, filename: &str) -> Vec<u8> {
        std::fs::read(self.0.join(filename)).unwrap()
    }

    fn entry_count(&self) -> usize {
        std::fs::read_dir(&self.0).unwrap().count()
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

async fn run(cli: &mut Command) -> Output {
    tokio::time::timeout(Duration::from_secs(15), cli.output())
        .await
        .expect("download timed out")
        .expect("failed to launch the CLI")
}

fn assert_success(output: Output) {
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
}

fn assert_error(output: Output, message: &str) {
    assert!(!output.status.success());
    let error = String::from_utf8_lossy(&output.stderr);
    assert!(error.contains(message), "{error}");
}

fn head(payload: &[u8], ranges: bool) -> Response {
    let response = Response::new("200 OK", payload);
    if ranges {
        response.header("Accept-Ranges", "bytes")
    } else {
        response
    }
}

fn partial(payload: &[u8], range: &str) -> Response {
    let (start, end) = range
        .strip_prefix("bytes=")
        .unwrap()
        .split_once('-')
        .unwrap();
    let start: usize = start.parse().unwrap();
    let end: usize = end.parse().unwrap();
    Response::new("206 Partial Content", &payload[start..=end]).header(
        "Content-Range",
        format!("bytes {start}-{end}/{}", payload.len()),
    )
}

#[tokio::test]
async fn downloads_exact_segments_and_caps_connections_for_small_files() {
    for (payload, connections, expected_ranges) in [
        (PAYLOAD, 3, ["bytes=0-2", "bytes=3-5", "bytes=6-10"]),
        (&PAYLOAD[..3], 99, ["bytes=0-0", "bytes=1-1", "bytes=2-2"]),
    ] {
        let server = Server::start(move |request, _| {
            if request.method == "HEAD" {
                return head(payload, true).header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''%2F..%5Ccaf%C3%A9.bin",
                );
            }
            partial(payload, request.range.as_deref().unwrap())
        })
        .await;

        let output = TempDir::new();
        assert_success(server.download(&output, connections).await);
        assert_eq!(output.read("café.bin"), payload);
        assert_eq!(output.entry_count(), 1);
        for range in expected_ranges {
            assert_eq!(server.count("GET", Some(range)), 1);
        }
        assert_eq!(server.requests.lock().unwrap().len(), 4);
    }
}

#[tokio::test]
async fn rejects_200_for_a_range_and_preserves_existing_output() {
    let server = Server::start(|request, _| {
        if request.method == "HEAD" {
            head(PAYLOAD, true)
        } else {
            Response::new("200 OK", PAYLOAD)
        }
    })
    .await;
    let output = TempDir::new();
    std::fs::write(output.0.join("file.bin"), b"previous").unwrap();

    assert_error(
        server.download(&output, 2).await,
        "HTTP 206 Partial Content",
    );
    assert_eq!(output.read("file.bin"), b"previous");
    assert_eq!(output.entry_count(), 1);
}

#[tokio::test]
async fn falls_back_to_single_stream_and_uses_userprofile_when_home_is_missing() {
    let server = Server::start(|request, _| {
        if request.method == "HEAD" {
            head(PAYLOAD, false)
        } else {
            Response::new("200 OK", PAYLOAD)
                .header("Content-Disposition", "attachment; filename=aux.bin")
        }
    })
    .await;
    let profile = TempDir::new();

    assert_success(
        run(server
            .cli(8)
            .env_remove("HOME")
            .env("USERPROFILE", &profile.0))
        .await,
    );
    assert_eq!(profile.read("Downloads/Aether/_aux.bin"), PAYLOAD);
    assert_eq!(server.count("GET", Some("bytes=0-0")), 1);
    assert_eq!(server.count("GET", None), 1);
}

#[tokio::test]
async fn retries_503_in_segmented_and_linear_downloads() {
    for segmented in [true, false] {
        let target = segmented.then_some("bytes=0-4");
        let server = Server::start(move |request, seen| {
            if request.method == "HEAD" {
                return head(PAYLOAD, true);
            }
            let range = request.range.as_deref();
            if range == target
                && seen
                    .iter()
                    .filter(|req| req.method == "GET" && req.range.as_deref() == target)
                    .count()
                    == 1
            {
                return Response::new("503 Service Unavailable", b"");
            }
            match range {
                Some(range) => partial(PAYLOAD, range),
                None => Response::new("200 OK", PAYLOAD),
            }
        })
        .await;
        let output = TempDir::new();

        assert_success(
            server
                .download(&output, if segmented { 2 } else { 1 })
                .await,
        );
        assert_eq!(output.read("file.bin"), PAYLOAD);
        assert_eq!(server.count("GET", target), 2);
    }
}

#[tokio::test]
async fn retries_a_connection_closed_mid_body_and_restarts_the_linear_download() {
    let server = Server::start(|request, seen| {
        if request.method == "HEAD" {
            return head(PAYLOAD, true);
        }
        if seen.len() == 2 {
            return Response::new("200 OK", b"incomplete").declared_length(PAYLOAD.len());
        }
        Response::new("200 OK", PAYLOAD)
    })
    .await;
    let output = TempDir::new();

    assert_success(server.download(&output, 1).await);
    assert_eq!(output.read("file.bin"), PAYLOAD);
    assert_eq!(server.count("GET", None), 2);
}

#[tokio::test]
async fn fails_immediately_on_404_in_probe_and_both_download_modes() {
    for (fail_head, connections, target) in [
        (true, 2, None),
        (false, 1, None),
        (false, 2, Some("bytes=0-4")),
    ] {
        let server = Server::start(move |request, _| {
            if request.method == "HEAD" && !fail_head {
                return head(PAYLOAD, true);
            }
            if fail_head || request.range.as_deref() == target {
                return Response::new("404 Not Found", b"");
            }
            partial(PAYLOAD, request.range.as_deref().unwrap())
        })
        .await;
        let output = TempDir::new();

        assert_error(server.download(&output, connections).await, "404 Not Found");
        assert_eq!(output.entry_count(), 0);
        assert_eq!(server.count("HEAD", None), 1);
        if fail_head {
            assert_eq!(server.requests.lock().unwrap().len(), 1);
        } else {
            assert_eq!(server.count("GET", target), 1);
        }
    }
}

#[tokio::test]
async fn rejects_a_truncated_segment_after_five_retries() {
    let server = Server::start(|request, _| match request.range.as_deref() {
        Some("bytes=0-4") => Response::new("206 Partial Content", &PAYLOAD[..4])
            .header("Content-Range", format!("bytes 0-4/{}", PAYLOAD.len())),
        Some(range) => partial(PAYLOAD, range),
        None => head(PAYLOAD, true),
    })
    .await;
    let output = TempDir::new();

    let result = server.download(&output, 2).await;
    assert!(String::from_utf8_lossy(&result.stderr).contains("5 reintentos"));
    assert_error(result, "Cuerpo HTTP truncado");
    assert_eq!(server.count("GET", Some("bytes=0-4")), 6);
    assert_eq!(server.count("GET", Some("bytes=5-10")), 1);
    assert_eq!(output.entry_count(), 0);
}

#[tokio::test]
async fn rejects_an_oversized_segment_or_mismatched_range() {
    for (reported_start, message) in [(0, "excede la longitud"), (1, "Content-Range inválido")] {
        let server = Server::start(move |request, _| match request.range.as_deref() {
            Some("bytes=0-4") => Response::new("206 Partial Content", &PAYLOAD[..6]).header(
                "Content-Range",
                format!("bytes {reported_start}-4/{}", PAYLOAD.len()),
            ),
            Some(range) => partial(PAYLOAD, range),
            None => head(PAYLOAD, true),
        })
        .await;
        let output = TempDir::new();

        assert_error(server.download(&output, 2).await, message);
        assert_eq!(server.count("GET", Some("bytes=0-4")), 1);
        assert_eq!(output.entry_count(), 0);
    }
}

#[cfg(unix)]
#[tokio::test]
async fn replaces_a_destination_symlink_without_writing_outside_the_output_directory() {
    let server = Server::start(|_, _| head(PAYLOAD, true)).await;
    let output = TempDir::new();
    let external = TempDir::new();
    let target = external.0.join("target.bin");
    std::fs::write(&target, b"original").unwrap();
    std::os::unix::fs::symlink(&target, output.0.join("file.bin")).unwrap();

    assert_success(server.download(&output, 1).await);
    assert_eq!(output.read("file.bin"), PAYLOAD);
    assert_eq!(external.read("target.bin"), b"original");
    assert!(!std::fs::symlink_metadata(output.0.join("file.bin"))
        .unwrap()
        .is_symlink());
}
