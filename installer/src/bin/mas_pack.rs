use std::path::PathBuf;
use std::process::ExitCode;

use auto_mas_installer::cli::InstallMode;
use auto_mas_installer::pe_payload::pack_installer_executable;

fn main() -> ExitCode {
    let mut stub: Option<PathBuf> = None;
    let mut source: Option<PathBuf> = None;
    let mut output: Option<PathBuf> = None;
    let mut version: Option<String> = None;
    let mut mode = InstallMode::Full;
    let mut zstd_level: i32 = 15;
    let mut delete_files = Vec::<String>::new();

    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--stub" => stub = args.next().map(PathBuf::from),
            "--source" => source = args.next().map(PathBuf::from),
            "--output" => output = args.next().map(PathBuf::from),
            "--version" => version = args.next(),
            "--mode" => {
                if let Some(m) = args.next() {
                    mode = match m.to_ascii_lowercase().as_str() {
                        "incremental" => InstallMode::Incremental,
                        _ => InstallMode::Full,
                    };
                }
            }
            "--zstd-level" => {
                if let Some(v) = args.next() {
                    if let Ok(lvl) = v.parse::<i32>() {
                        zstd_level = lvl.clamp(1, 22);
                    }
                }
            }
            "--delete-file" => {
                if let Some(rel) = args.next() {
                    delete_files.push(rel);
                }
            }
            other => {
                eprintln!("Unknown argument: {other}");
                return ExitCode::from(2);
            }
        }
    }

    let (Some(stub), Some(source), Some(output), Some(version)) = (stub, source, output, version)
    else {
        eprintln!(
            "Usage: mas-pack --stub <stub.exe> --source <win-unpacked> --output <AUTO-MAS-Setup.exe> --version <vX.Y.Z> [--mode full|incremental] [--zstd-level 15] [--delete-file <rel>]"
        );
        return ExitCode::from(2);
    };

    match pack_installer_executable(&stub, &source, &output, &version, mode, delete_files, zstd_level)
    {
        Ok(manifest) => {
            let final_size = std::fs::metadata(&output).map(|m| m.len()).unwrap_or(0);
            println!(
                "Packed {} ({:?}): {} files, {:.1} MB raw -> {:.1} MB single-file installer (sha256: {})",
                output.display(),
                manifest.install_mode,
                manifest.file_count,
                manifest.total_bytes as f64 / (1024.0 * 1024.0),
                final_size as f64 / (1024.0 * 1024.0),
                &manifest.payload_sha256[..16],
            );
            ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("mas-pack failed: {err}");
            ExitCode::from(1)
        }
    }
}
