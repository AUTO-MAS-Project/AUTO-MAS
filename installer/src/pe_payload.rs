use std::fs::{self, File};
use std::io::{self, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::cli::InstallMode;

pub const FOOTER_MAGIC: &[u8; 8] = b"AMASPK01";
pub const FOOTER_SIZE: usize = 64;
pub const FILE_OVERHEAD_BYTES: u64 = 450 * 1024;

/// Preserved user/runtime directories skipped when scanning a live app folder as a source
/// and protected during overwrite upgrades unless explicitly present in the payload.
pub const PRESERVED_USER_DIRS: &[&str] = &[
    "config",
    "data",
    "logs",
    "history",
    "backup",
    "frontend-tools",
    "runtime-state",
    "temp",
    "debug",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PayloadManifest {
    pub version: String,
    #[serde(default)]
    pub install_mode: InstallMode,
    pub file_count: u64,
    pub total_bytes: u64,
    pub weighted_total_bytes: u64,
    pub payload_sha256: String,
    /// Relative paths to remove during incremental updates (reserved for future delta packs).
    #[serde(default)]
    pub delete_files: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct EmbeddedPayload {
    pub payload_offset: u64,
    pub payload_len: u64,
    pub manifest: PayloadManifest,
}

#[derive(Debug, Clone)]
struct SourceEntry {
    rel_path: String,
    abs_path: PathBuf,
    size: u64,
}

/// Collect and balance source files so progress advances smoothly across small & large files.
fn collect_balanced_entries(source_dir: &Path) -> io::Result<Vec<SourceEntry>> {
    let mut all = Vec::new();
    collect_recursive(source_dir, source_dir, &mut all)?;
    all.sort_by(|a, b| a.rel_path.cmp(&b.rel_path));

    let mut early = Vec::new();
    let mut root_files = Vec::new();
    let mut small_files = Vec::new();

    for item in all {
        let lower = item.rel_path.to_ascii_lowercase();
        if lower.starts_with("locales/") || lower.starts_with("resources/") {
            early.push(item);
        } else if !item.rel_path.contains('/') {
            root_files.push(item);
        } else {
            small_files.push(item);
        }
    }

    if root_files.is_empty() || small_files.is_empty() {
        let mut combined = Vec::with_capacity(early.len() + root_files.len() + small_files.len());
        combined.extend(early);
        combined.extend(root_files);
        combined.extend(small_files);
        return Ok(combined);
    }

    // Interleave large root binaries evenly across nested small files to avoid tail speed bursts.
    let mut interleaved = Vec::with_capacity(early.len() + root_files.len() + small_files.len());
    interleaved.extend(early);
    let stride = (small_files.len() / root_files.len()).max(1);
    let mut root_iter = root_files.into_iter();
    for (idx, item) in small_files.into_iter().enumerate() {
        if idx % stride == 0 {
            if let Some(root_item) = root_iter.next() {
                interleaved.push(root_item);
            }
        }
        interleaved.push(item);
    }
    interleaved.extend(root_iter);
    Ok(interleaved)
}

fn collect_recursive(root: &Path, dir: &Path, out: &mut Vec<SourceEntry>) -> io::Result<()> {
    for entry_res in fs::read_dir(dir)? {
        let entry = entry_res?;
        let path = entry.path();
        let meta = fs::symlink_metadata(&path)?;
        if meta.file_type().is_symlink() {
            continue;
        }
        let rel = path
            .strip_prefix(root)
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))?;
        let rel_str = rel.to_string_lossy().replace('\\', "/");
        if meta.is_dir() {
            let first_segment = rel_str.split('/').next().unwrap_or("");
            if PRESERVED_USER_DIRS
                .iter()
                .any(|name| name.eq_ignore_ascii_case(first_segment))
            {
                continue;
            }
            collect_recursive(root, &path, out)?;
        } else if meta.is_file() {
            out.push(SourceEntry {
                rel_path: rel_str,
                abs_path: path,
                size: meta.len(),
            });
        }
    }
    Ok(())
}

struct HashingWriter<W: Write> {
    inner: W,
    hasher: Sha256,
    written: u64,
}

impl<W: Write> HashingWriter<W> {
    fn new(inner: W) -> Self {
        Self {
            inner,
            hasher: Sha256::new(),
            written: 0,
        }
    }

    fn finish(self) -> (W, String, u64) {
        let digest = self.hasher.finalize();
        let hex = bytes_to_hex(&digest);
        (self.inner, hex, self.written)
    }
}

impl<W: Write> Write for HashingWriter<W> {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        let n = self.inner.write(buf)?;
        self.hasher.update(&buf[..n]);
        self.written += n as u64;
        Ok(n)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.inner.flush()
    }
}

pub fn bytes_to_hex(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut s, "{b:02x}");
    }
    s
}

/// Pack stub executable + zstd-compressed tar payload + JSON manifest + 64-byte footer.
pub fn pack_installer_executable(
    stub_path: &Path,
    source_dir: &Path,
    output_path: &Path,
    version: &str,
    install_mode: InstallMode,
    delete_files: Vec<String>,
    zstd_level: i32,
) -> io::Result<PayloadManifest> {
    let entries = collect_balanced_entries(source_dir)?;
    if entries.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "source directory contains no installable files",
        ));
    }

    let total_bytes: u64 = entries.iter().map(|e| e.size).sum();
    let file_count = entries.len() as u64;
    let weighted_total_bytes = total_bytes + file_count * FILE_OVERHEAD_BYTES;

    if let Some(parent) = output_path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent)?;
        }
    }

    let out_file = File::create(output_path)?;
    let mut writer = BufWriter::new(out_file);

    // 1. Copy stub PE bytes verbatim
    let mut stub_file = File::open(stub_path)?;
    let payload_offset = io::copy(&mut stub_file, &mut writer)?;
    writer.flush()?;

    // 2. Stream tar -> zstd -> HashingWriter directly into the output executable
    let hashing = HashingWriter::new(writer);
    let zstd_encoder = zstd::stream::write::Encoder::new(hashing, zstd_level)?;
    let mut tar_builder = tar::Builder::new(zstd_encoder);

    for item in &entries {
        let mut src = File::open(&item.abs_path)?;
        let mut header = tar::Header::new_gnu();
        header.set_size(item.size);
        header.set_mode(0o644);
        header.set_cksum();
        tar_builder.append_data(&mut header, &item.rel_path, &mut src)?;
    }

    let zstd_encoder = tar_builder.into_inner()?;
    let hashing = zstd_encoder.finish()?;
    let (mut writer, payload_sha256, payload_len) = hashing.finish();

    // 3. Write JSON manifest
    let manifest = PayloadManifest {
        version: version.to_string(),
        install_mode,
        file_count,
        total_bytes,
        weighted_total_bytes,
        payload_sha256,
        delete_files,
    };
    let manifest_bytes = serde_json::to_vec(&manifest)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let manifest_offset = payload_offset + payload_len;
    let manifest_len = manifest_bytes.len() as u64;
    writer.write_all(&manifest_bytes)?;

    // 4. Write fixed 64-byte footer
    let mut footer = [0u8; FOOTER_SIZE];
    footer[0..8].copy_from_slice(FOOTER_MAGIC);
    footer[8..16].copy_from_slice(&payload_offset.to_le_bytes());
    footer[16..24].copy_from_slice(&payload_len.to_le_bytes());
    footer[24..32].copy_from_slice(&manifest_offset.to_le_bytes());
    footer[32..40].copy_from_slice(&manifest_len.to_le_bytes());
    // Bytes 40..64 reserved (zeros)
    writer.write_all(&footer)?;
    writer.flush()?;

    Ok(manifest)
}

/// Inspect the PE Security Directory (`IMAGE_DIRECTORY_ENTRY_SECURITY`) to determine the exact
/// end offset of payload data BEFORE any appended Authenticode signature (`WIN_CERTIFICATE`).
fn pe_payload_end_before_authenticode(file: &mut File, file_len: u64) -> io::Result<u64> {
    if file_len < 0x40 {
        return Ok(file_len);
    }
    file.seek(SeekFrom::Start(0))?;
    let mut dos = [0u8; 0x40];
    file.read_exact(&mut dos)?;
    if &dos[0..2] != b"MZ" {
        return Ok(file_len);
    }
    let pe_offset = u32::from_le_bytes([dos[0x3c], dos[0x3d], dos[0x3e], dos[0x3f]]) as u64;
    if pe_offset + 24 + 160 > file_len {
        return Ok(file_len);
    }

    file.seek(SeekFrom::Start(pe_offset))?;
    let mut pe_hdr = [0u8; 24];
    file.read_exact(&mut pe_hdr)?;
    if &pe_hdr[0..4] != b"PE\0\0" {
        return Ok(file_len);
    }

    let opt_offset = pe_offset + 24;
    file.seek(SeekFrom::Start(opt_offset))?;
    let mut magic_buf = [0u8; 2];
    file.read_exact(&mut magic_buf)?;
    let opt_magic = u16::from_le_bytes(magic_buf);

    // DataDirectory[4] is IMAGE_DIRECTORY_ENTRY_SECURITY (VirtualAddress is a raw file offset!)
    let sec_dir_offset = match opt_magic {
        0x20b => opt_offset + 112 + 4 * 8, // PE32+ (64-bit)
        0x10b => opt_offset + 96 + 4 * 8,  // PE32 (32-bit)
        _ => return Ok(file_len),
    };
    if sec_dir_offset + 8 > file_len {
        return Ok(file_len);
    }

    file.seek(SeekFrom::Start(sec_dir_offset))?;
    let mut sec_dir = [0u8; 8];
    file.read_exact(&mut sec_dir)?;
    let cert_file_offset = u32::from_le_bytes([sec_dir[0], sec_dir[1], sec_dir[2], sec_dir[3]]) as u64;
    let cert_size = u32::from_le_bytes([sec_dir[4], sec_dir[5], sec_dir[6], sec_dir[7]]) as u64;

    if cert_file_offset > 0 && cert_size > 0 && cert_file_offset <= file_len {
        Ok(cert_file_offset)
    } else {
        Ok(file_len)
    }
}

/// Locate and parse the embedded payload & manifest from an unsigned or Authenticode-signed exe.
pub fn read_embedded_payload(exe_path: &Path) -> io::Result<EmbeddedPayload> {
    let mut file = File::open(exe_path)?;
    let file_len = file.metadata()?.len();
    let effective_end = pe_payload_end_before_authenticode(&mut file, file_len)?;
    if effective_end < FOOTER_SIZE as u64 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "executable does not contain an embedded AUTO-MAS installer payload",
        ));
    }

    // Authenticode may append 0..7 bytes of zero alignment padding before WIN_CERTIFICATE.
    let max_pad = effective_end.saturating_sub(FOOTER_SIZE as u64).min(16);
    for pad in 0..=max_pad {
        let footer_end = effective_end - pad;
        let footer_start = footer_end - FOOTER_SIZE as u64;
        file.seek(SeekFrom::Start(footer_start))?;
        let mut footer = [0u8; FOOTER_SIZE];
        file.read_exact(&mut footer)?;
        if &footer[0..8] != FOOTER_MAGIC {
            continue;
        }
        let payload_offset = u64::from_le_bytes(footer[8..16].try_into().unwrap());
        let payload_len = u64::from_le_bytes(footer[16..24].try_into().unwrap());
        let manifest_offset = u64::from_le_bytes(footer[24..32].try_into().unwrap());
        let manifest_len = u64::from_le_bytes(footer[32..40].try_into().unwrap());

        if payload_offset
            .checked_add(payload_len)
            .map_or(true, |end| end != manifest_offset)
            || manifest_offset
                .checked_add(manifest_len)
                .map_or(true, |end| end != footer_start)
            || manifest_len > 16 * 1024 * 1024
        {
            continue;
        }

        file.seek(SeekFrom::Start(manifest_offset))?;
        let mut manifest_bytes = vec![0u8; manifest_len as usize];
        file.read_exact(&mut manifest_bytes)?;
        let manifest: PayloadManifest = serde_json::from_slice(&manifest_bytes)
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;

        return Ok(EmbeddedPayload {
            payload_offset,
            payload_len,
            manifest,
        });
    }

    Err(io::Error::new(
        io::ErrorKind::InvalidData,
        "embedded AUTO-MAS installer payload footer not found",
    ))
}

/// Bounded file reader that computes SHA-256 of the compressed payload stream on the fly.
pub struct VerifiedPayloadReader {
    reader: BufReader<File>,
    remaining: u64,
    hasher: Sha256,
}

impl VerifiedPayloadReader {
    pub fn open(exe_path: &Path, embedded: &EmbeddedPayload) -> io::Result<Self> {
        let mut file = File::open(exe_path)?;
        file.seek(SeekFrom::Start(embedded.payload_offset))?;
        Ok(Self {
            reader: BufReader::with_capacity(256 * 1024, file),
            remaining: embedded.payload_len,
            hasher: Sha256::new(),
        })
    }

    /// Consume any remaining compressed trailer bytes (e.g. zstd epilogue) and verify SHA-256.
    pub fn finish_and_verify(mut self, expected_sha256: &str) -> io::Result<()> {
        let mut drain = [0u8; 8192];
        while self.remaining > 0 {
            let n = self.read(&mut drain)?;
            if n == 0 {
                break;
            }
        }
        let actual = bytes_to_hex(&self.hasher.finalize());
        if !actual.eq_ignore_ascii_case(expected_sha256) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("payload checksum mismatch: expected {expected_sha256}, got {actual}"),
            ));
        }
        Ok(())
    }
}

impl Read for VerifiedPayloadReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.remaining == 0 {
            return Ok(0);
        }
        let max_len = (buf.len() as u64).min(self.remaining) as usize;
        let n = self.reader.read(&mut buf[..max_len])?;
        self.hasher.update(&buf[..n]);
        self.remaining -= n as u64;
        Ok(n)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("mas-pe-test-{label}-{nanos}"));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// Build a minimal valid PE32+ stub with an empty Security DataDirectory[4].
    fn minimal_pe64_stub() -> Vec<u8> {
        let mut buf = vec![0u8; 512];
        buf[0..2].copy_from_slice(b"MZ");
        let pe_off: u32 = 0x80;
        buf[0x3c..0x40].copy_from_slice(&pe_off.to_le_bytes());
        buf[0x80..0x84].copy_from_slice(b"PE\0\0");
        // Optional header starts at 0x80 + 24 = 0x98
        buf[0x98..0x9a].copy_from_slice(&0x20bu16.to_le_bytes());
        buf
    }

    /// Simulate SignPath Authenticode signing: optional alignment zero pad + WIN_CERTIFICATE + DataDirectory[4].
    fn simulate_authenticode_sign(exe_path: &Path, pad_bytes: usize) {
        let mut bytes = fs::read(exe_path).unwrap();
        bytes.extend(std::iter::repeat(0u8).take(pad_bytes));
        let cert_offset = bytes.len() as u32;
        let fake_cert = vec![0x30u8; 256];
        let cert_size = fake_cert.len() as u32;
        bytes.extend_from_slice(&fake_cert);
        // Patch PE32+ DataDirectory[4] at opt_offset (0x98) + 112 + 32 = 0x128
        let sec_dir = 0x98 + 112 + 4 * 8;
        bytes[sec_dir..sec_dir + 4].copy_from_slice(&cert_offset.to_le_bytes());
        bytes[sec_dir + 4..sec_dir + 8].copy_from_slice(&cert_size.to_le_bytes());
        fs::write(exe_path, bytes).unwrap();
    }

    #[test]
    fn pack_and_read_unsigned_and_authenticode_signed_pe() {
        let root = make_temp_dir("signed");
        let src = root.join("src");
        fs::create_dir_all(src.join("resources")).unwrap();
        fs::create_dir_all(src.join("config")).unwrap();
        fs::write(src.join("AUTO-MAS.exe"), b"binary-payload-content").unwrap();
        fs::write(src.join("resources/app.asar"), b"asar-data").unwrap();
        // User data folder must be excluded from payload packing
        fs::write(src.join("config/user.yaml"), b"secret: true").unwrap();

        let stub = root.join("stub.exe");
        fs::write(&stub, minimal_pe64_stub()).unwrap();
        let out = root.join("AUTO-MAS-Setup.exe");

        let packed = pack_installer_executable(
            &stub,
            &src,
            &out,
            "v5.10.0-beta.1",
            InstallMode::Full,
            vec![],
            3,
        )
        .unwrap();
        assert_eq!(packed.file_count, 2);
        assert_eq!(packed.version, "v5.10.0-beta.1");

        // 1. Unsigned read
        let unsigned = read_embedded_payload(&out).unwrap();
        assert_eq!(unsigned.manifest, packed);

        // 2. Signed with 5 bytes of 8-byte alignment padding before WIN_CERTIFICATE
        simulate_authenticode_sign(&out, 5);
        let signed = read_embedded_payload(&out).unwrap();
        assert_eq!(signed.manifest, packed);
        assert_eq!(signed.payload_offset, unsigned.payload_offset);
        assert_eq!(signed.payload_len, unsigned.payload_len);

        // 3. Streaming SHA-256 verification succeeds on signed exe
        let reader = VerifiedPayloadReader::open(&out, &signed).unwrap();
        reader.finish_and_verify(&signed.manifest.payload_sha256).unwrap();

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn detects_tampered_payload_sha256_and_supports_incremental_manifest() {
        let root = make_temp_dir("tamper");
        let src = root.join("src");
        fs::create_dir_all(&src).unwrap();
        fs::write(src.join("AUTO-MAS.exe"), b"v2-binary").unwrap();
        let stub = root.join("stub.exe");
        fs::write(&stub, minimal_pe64_stub()).unwrap();
        let out = root.join("AUTO-MAS-Setup.exe");

        let packed = pack_installer_executable(
            &stub,
            &src,
            &out,
            "v5.10.0",
            InstallMode::Incremental,
            vec!["old-obsolete.dll".to_string()],
            3,
        )
        .unwrap();
        assert_eq!(packed.install_mode, InstallMode::Incremental);
        assert_eq!(packed.delete_files, vec!["old-obsolete.dll".to_string()]);

        // Flip 1 byte inside payload region
        let mut bytes = fs::read(&out).unwrap();
        bytes[512] ^= 0xff;
        fs::write(&out, bytes).unwrap();

        let embedded = read_embedded_payload(&out).unwrap();
        let reader = VerifiedPayloadReader::open(&out, &embedded).unwrap();
        assert!(reader.finish_and_verify(&embedded.manifest.payload_sha256).is_err());

        let _ = fs::remove_dir_all(&root);
    }
}
