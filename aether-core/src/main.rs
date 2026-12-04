mod downloader;
mod filename;
mod segment;

use clap::Parser;
use std::path::PathBuf;

#[derive(Parser, Debug)]
#[command(name = "aether-core")]
#[command(version)]
#[command(about = "Aether High-Speed Download Accelerator — Pure Rust Engine", long_about = None)]
struct Args {
    /// URL directa del archivo a descargar
    #[arg(required = true)]
    url: String,

    /// Número de conexiones concurrentes paralelas (1 a 32)
    #[arg(short = 'c', long = "connections", default_value_t = 8)]
    connections: usize,

    /// Directorio de destino para la descarga
    #[arg(short = 'o', long = "output")]
    output: Option<PathBuf>,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args = Args::parse();

    let output_dir = args.output.unwrap_or_else(|| {
        let home = std::env::var_os("HOME")
            .filter(|path| !path.is_empty())
            .or_else(|| std::env::var_os("USERPROFILE").filter(|path| !path.is_empty()))
            .map_or_else(|| PathBuf::from("."), PathBuf::from);
        let descargas = home.join("Descargas");
        if descargas.is_dir() {
            descargas.join("Aether")
        } else {
            home.join("Downloads").join("Aether")
        }
    });

    let dl = downloader::Downloader::new(args.url, output_dir, args.connections)?;
    dl.download().await?;

    Ok(())
}
