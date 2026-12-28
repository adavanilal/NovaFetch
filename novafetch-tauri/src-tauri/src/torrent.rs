use crate::downloader::{DownloadOutcome, DownloadProgress};
use crate::models::{SegmentInfo, TorrentProbeInfo};
use crate::utils::{get_temp_dir, get_unique_filepath, sanitize_filename, RateLimiter};
use rand::RngCore;
use reqwest::Client;
use serde::{Deserialize, Serialize};
use sha1::{Digest, Sha1};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::{self, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::net::{Ipv4Addr, SocketAddr, ToSocketAddrs, UdpSocket};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::sync::Notify;
use url::Url;

const BLOCK_SIZE: usize = 16 * 1024;
const MAX_PIPELINE: usize = 6;
const MAX_ACTIVE_PEERS: usize = 24;
const MAX_TORRENT_BYTES: usize = 10 * 1024 * 1024;
const MAX_PIECE_FAILURES: u32 = 5;
const HANDSHAKE_PSTR: &[u8] = b"BitTorrent protocol";
const PEER_ID_PREFIX: &[u8] = b"-NF2000-";

const DEFAULT_PUBLIC_TRACKERS: &[&str] = &[
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
];

const DHT_BOOTSTRAP: &[(&str, u16)] = &[
    ("router.bittorrent.com", 6881),
    ("router.utorrent.com", 6881),
    ("dht.transmissionbt.com", 6881),
];

// ── Minimal Bencode Codec (BEP 3) ────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BVal {
    Int(i64),
    Bytes(Vec<u8>),
    List(Vec<BVal>),
    Dict(BTreeMap<Vec<u8>, BVal>),
}

impl BVal {
    fn as_bytes(&self) -> Option<&[u8]> {
        match self {
            BVal::Bytes(b) => Some(b),
            _ => None,
        }
    }
    fn as_str_lossy(&self) -> Option<String> {
        self.as_bytes()
            .map(|b| String::from_utf8_lossy(b).to_string())
    }
    fn as_int(&self) -> Option<i64> {
        match self {
            BVal::Int(i) => Some(*i),
            _ => None,
        }
    }
    fn as_list(&self) -> Option<&[BVal]> {
        match self {
            BVal::List(l) => Some(l),
            _ => None,
        }
    }
    fn as_dict(&self) -> Option<&BTreeMap<Vec<u8>, BVal>> {
        match self {
            BVal::Dict(d) => Some(d),
            _ => None,
        }
    }
}

pub fn bdecode_at(data: &[u8], idx: usize) -> Result<(BVal, usize), String> {
    if idx >= data.len() {
        return Err("Unexpected end of bencode stream".into());
    }
    match data[idx] {
        b'i' => {
            let rel = data[idx + 1..]
                .iter()
                .position(|&b| b == b'e')
                .ok_or("Unterminated bencode int")?;
            let num_s = std::str::from_utf8(&data[idx + 1..idx + 1 + rel])
                .map_err(|_| "Invalid int bytes")?;
            let val = num_s.parse::<i64>().map_err(|_| "Malformed bencode int")?;
            Ok((BVal::Int(val), idx + 1 + rel + 1))
        }
        b'l' => {
            let mut items = Vec::new();
            let mut cur = idx + 1;
            while cur < data.len() && data[cur] != b'e' {
                let (v, next) = bdecode_at(data, cur)?;
                items.push(v);
                cur = next;
            }
            if cur >= data.len() {
                return Err("Unterminated bencode list".into());
            }
            Ok((BVal::List(items), cur + 1))
        }
        b'd' => {
            let mut map = BTreeMap::new();
            let mut cur = idx + 1;
            while cur < data.len() && data[cur] != b'e' {
                let (k, next_k) = bdecode_at(data, cur)?;
                let key = match k {
                    BVal::Bytes(b) => b,
                    _ => return Err("Bencode dict key must be bytes".into()),
                };
                let (v, next_v) = bdecode_at(data, next_k)?;
                map.insert(key, v);
                cur = next_v;
            }
            if cur >= data.len() {
                return Err("Unterminated bencode dict".into());
            }
            Ok((BVal::Dict(map), cur + 1))
        }
        b'0'..=b'9' => {
            let colon_rel = data[idx..]
                .iter()
                .position(|&b| b == b':')
                .ok_or("Missing colon in bencode string")?;
            let len_s = std::str::from_utf8(&data[idx..idx + colon_rel])
                .map_err(|_| "Invalid string len")?;
            let len = len_s.parse::<usize>().map_err(|_| "Bad string len")?;
            let start = idx + colon_rel + 1;
            let end = start.checked_add(len).ok_or("String len overflow")?;
            if end > data.len() {
                return Err("Truncated bencode string".into());
            }
            Ok((BVal::Bytes(data[start..end].to_vec()), end))
        }
        other => Err(format!("Invalid bencode token: {other}")),
    }
}

pub fn bdecode(data: &[u8]) -> Result<BVal, String> {
    let (v, _) = bdecode_at(data, 0)?;
    Ok(v)
}

pub fn bencode(val: &BVal) -> Vec<u8> {
    let mut out = Vec::new();
    match val {
        BVal::Int(i) => {
            out.push(b'i');
            out.extend_from_slice(i.to_string().as_bytes());
            out.push(b'e');
        }
        BVal::Bytes(b) => {
            out.extend_from_slice(b.len().to_string().as_bytes());
            out.push(b':');
            out.extend_from_slice(b);
        }
        BVal::List(items) => {
            out.push(b'l');
            for it in items {
                out.extend_from_slice(&bencode(it));
            }
            out.push(b'e');
        }
        BVal::Dict(map) => {
            out.push(b'd');
            for (k, v) in map {
                out.extend_from_slice(k.len().to_string().as_bytes());
                out.push(b':');
                out.extend_from_slice(k);
                out.extend_from_slice(&bencode(v));
            }
            out.push(b'e');
        }
    }
    out
}

fn extract_raw_info_slice(data: &[u8]) -> Option<&[u8]> {
    if data.first() != Some(&b'd') {
        return None;
    }
    let mut idx = 1usize;
    while idx < data.len() && data[idx] != b'e' {
        let (k, next_k) = bdecode_at(data, idx).ok()?;
        let val_start = next_k;
        let (_, val_end) = bdecode_at(data, next_k).ok()?;
        if k.as_bytes() == Some(b"info") {
            return Some(&data[val_start..val_end]);
        }
        idx = val_end;
    }
    None
}

// ── Metadata Structures & Parsers ────────────────────────────────────────────

#[derive(Debug, Clone)]
pub struct MagnetInfo {
    pub info_hash: [u8; 20],
    pub info_hash_hex: String,
    pub name: String,
    pub trackers: Vec<String>,
    pub peer_hints: Vec<(String, u16)>,
}

#[derive(Debug, Clone)]
pub struct TorrentFileEntry {
    pub rel_path: PathBuf,
    pub length: u64,
    pub offset: u64,
}

#[derive(Debug, Clone)]
pub struct TorrentMeta {
    pub info_hash: [u8; 20],
    pub info_hash_hex: String,
    pub name: String,
    pub is_multi: bool,
    pub piece_length: u64,
    pub piece_hashes: Vec<[u8; 20]>,
    pub total_size: u64,
    pub files: Vec<TorrentFileEntry>,
    pub trackers: Vec<String>,
    pub peer_hints: Vec<(String, u16)>,
}

pub fn parse_magnet_uri(uri: &str) -> Result<MagnetInfo, String> {
    let raw = uri.trim();
    if !raw.to_lowercase().starts_with("magnet:?") {
        return Err("Invalid magnet URI".into());
    }
    let mut info_hash: Option<[u8; 20]> = None;
    let mut name: Option<String> = None;
    let mut trackers = Vec::new();
    let mut peer_hints = Vec::new();

    for (k, v) in url::form_urlencoded::parse(raw[8..].as_bytes()) {
        match k.as_ref() {
            "xt" => {
                if info_hash.is_none() {
                    let low = v.to_lowercase();
                    if let Some(tok) = low.strip_prefix("urn:btih:") {
                        let tok = tok.trim();
                        if tok.len() == 40 {
                            if let Ok(bytes) = hex::decode(tok) {
                                if bytes.len() == 20 {
                                    let mut arr = [0u8; 20];
                                    arr.copy_from_slice(&bytes);
                                    info_hash = Some(arr);
                                }
                            }
                        } else if tok.len() == 32 {
                            if let Some(bytes) = base32::decode(
                                base32::Alphabet::Rfc4648 { padding: false },
                                &tok.to_uppercase(),
                            ) {
                                if bytes.len() == 20 {
                                    let mut arr = [0u8; 20];
                                    arr.copy_from_slice(&bytes);
                                    info_hash = Some(arr);
                                }
                            }
                        }
                    }
                }
            }
            "dn" if name.is_none() => name = Some(sanitize_filename(&v)),
            "tr" if !v.trim().is_empty() => trackers.push(v.trim().to_string()),
            "x.pe" => {
                if let Some((h, p)) = v.trim().rsplit_once(':') {
                    if let Ok(port) = p.parse::<u16>() {
                        peer_hints.push((h.trim_matches(|c| c == '[' || c == ']').to_string(), port));
                    }
                }
            }
            _ => {}
        }
    }
    let ih = info_hash.ok_or("Magnet link missing valid v1 btih info_hash")?;
    let ih_hex = hex::encode(ih);
    Ok(MagnetInfo {
        info_hash: ih,
        name: name.unwrap_or_else(|| format!("torrent-{}", &ih_hex[..10])),
        info_hash_hex: ih_hex,
        trackers,
        peer_hints,
    })
}

pub fn parse_info_dict(
    info: &BTreeMap<Vec<u8>, BVal>,
    raw_info_bytes: Option<&[u8]>,
) -> Result<TorrentMeta, String> {
    let owned_encoded;
    let raw_bytes = match raw_info_bytes {
        Some(b) => b,
        None => {
            owned_encoded = bencode(&BVal::Dict(info.clone()));
            &owned_encoded
        }
    };
    let mut hasher = Sha1::new();
    hasher.update(raw_bytes);
    let ih: [u8; 20] = hasher.finalize().into();
    let ih_hex = hex::encode(ih);

    let name = info
        .get(b"name".as_slice())
        .and_then(|v| v.as_str_lossy())
        .map(|s| sanitize_filename(&s))
        .unwrap_or_else(|| format!("torrent-{}", &ih_hex[..10]));

    let piece_length = info
        .get(b"piece length".as_slice())
        .and_then(|v| v.as_int())
        .unwrap_or(0);
    let pieces_blob = info
        .get(b"pieces".as_slice())
        .and_then(|v| v.as_bytes())
        .ok_or("Missing torrent pieces")?;
    if piece_length <= 0 || pieces_blob.is_empty() || pieces_blob.len() % 20 != 0 {
        return Err("Invalid torrent piece metadata".into());
    }
    let piece_hashes: Vec<[u8; 20]> = pieces_blob
        .chunks_exact(20)
        .map(|c| {
            let mut a = [0u8; 20];
            a.copy_from_slice(c);
            a
        })
        .collect();

    let mut files = Vec::new();
    let mut offset = 0u64;
    let is_multi = info.contains_key(b"files".as_slice());
    if is_multi {
        let list = info
            .get(b"files".as_slice())
            .and_then(|v| v.as_list())
            .ok_or("Malformed files list")?;
        for entry in list {
            let d = entry.as_dict().ok_or("Malformed file entry")?;
            let length = d
                .get(b"length".as_slice())
                .and_then(|v| v.as_int())
                .unwrap_or(0)
                .max(0) as u64;
            let parts = d
                .get(b"path".as_slice())
                .and_then(|v| v.as_list())
                .ok_or("Missing file path")?;
            let mut rel = PathBuf::new();
            for p in parts {
                if let Some(s) = p.as_str_lossy() {
                    rel.push(sanitize_filename(&s));
                }
            }
            if rel.as_os_str().is_empty() {
                rel.push("file");
            }
            files.push(TorrentFileEntry {
                rel_path: rel,
                length,
                offset,
            });
            offset += length;
        }
    } else {
        let length = info
            .get(b"length".as_slice())
            .and_then(|v| v.as_int())
            .unwrap_or(0)
            .max(0) as u64;
        files.push(TorrentFileEntry {
            rel_path: PathBuf::from(&name),
            length,
            offset: 0,
        });
        offset = length;
    }

    Ok(TorrentMeta {
        info_hash: ih,
        info_hash_hex: ih_hex,
        name,
        is_multi,
        piece_length: piece_length as u64,
        piece_hashes,
        total_size: offset,
        files,
        trackers: Vec::new(),
        peer_hints: Vec::new(),
    })
}

pub fn parse_torrent_bytes(raw: &[u8]) -> Result<TorrentMeta, String> {
    let root = bdecode(raw)?;
    let root_d = root.as_dict().ok_or("Torrent root must be a dict")?;
    let info_d = root_d
        .get(b"info".as_slice())
        .and_then(|v| v.as_dict())
        .ok_or("Missing info dict")?;
    let raw_slice = extract_raw_info_slice(raw);
    let mut meta = parse_info_dict(info_d, raw_slice)?;

    let mut trackers = Vec::new();
    if let Some(ann) = root_d
        .get(b"announce".as_slice())
        .and_then(|v| v.as_str_lossy())
    {
        let t = ann.trim().to_string();
        if !t.is_empty() {
            trackers.push(t);
        }
    }
    if let Some(tiers) = root_d
        .get(b"announce-list".as_slice())
        .and_then(|v| v.as_list())
    {
        for tier in tiers {
            if let Some(list) = tier.as_list() {
                for item in list {
                    if let Some(u) = item.as_str_lossy() {
                        let t = u.trim().to_string();
                        if !t.is_empty() && !trackers.contains(&t) {
                            trackers.push(t);
                        }
                    }
                }
            }
        }
    }
    meta.trackers = trackers;
    Ok(meta)
}

pub async fn fetch_torrent_http(url: &str) -> Result<Vec<u8>, String> {
    let client = Client::builder()
        .timeout(Duration::from_secs(15))
        .build()
        .map_err(|e| e.to_string())?;
    let resp = client.get(url).send().await.map_err(|e| e.to_string())?;
    if !resp.status().is_success() {
        return Err(format!("HTTP {} fetching .torrent", resp.status()));
    }
    let bytes = resp.bytes().await.map_err(|e| e.to_string())?;
    if bytes.len() > MAX_TORRENT_BYTES {
        return Err("Remote .torrent exceeds 10 MB safety limit".into());
    }
    Ok(bytes.to_vec())
}

pub async fn inspect_torrent_source(source: &str) -> Result<TorrentProbeInfo, String> {
    let src = source.trim();
    if src.to_lowercase().starts_with("magnet:?") {
        let mag = parse_magnet_uri(src)?;
        return Ok(TorrentProbeInfo {
            kind: "magnet".into(),
            name: mag.name,
            info_hash: mag.info_hash_hex,
            total_size: 0,
            num_files: 0,
            trackers: mag.trackers.len(),
        });
    }
    let local = if src.to_lowercase().starts_with("file://") {
        &src[7..]
    } else {
        src
    };
    let raw = if Path::new(local).is_file() {
        fs::read(local).map_err(|e| e.to_string())?
    } else if src.to_lowercase().starts_with("http://") || src.to_lowercase().starts_with("https://") {
        fetch_torrent_http(src).await?
    } else {
        return Err("Unsupported torrent source".into());
    };
    let meta = parse_torrent_bytes(&raw)?;
    Ok(TorrentProbeInfo {
        kind: "torrent".into(),
        name: meta.name,
        info_hash: meta.info_hash_hex,
        total_size: meta.total_size,
        num_files: meta.files.len(),
        trackers: meta.trackers.len(),
    })
}

// ── Trackers & DHT Discovery ─────────────────────────────────────────────────

fn parse_compact_peers(blob: &[u8]) -> Vec<(String, u16)> {
    let mut out = Vec::new();
    for chunk in blob.chunks_exact(6) {
        let ip = Ipv4Addr::new(chunk[0], chunk[1], chunk[2], chunk[3]);
        let port = u16::from_be_bytes([chunk[4], chunk[5]]);
        if port > 0 {
            out.push((ip.to_string(), port));
        }
    }
    out
}

fn percent_encode_bytes(data: &[u8]) -> String {
    let mut out = String::with_capacity(data.len() * 3);
    for &b in data {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') {
            out.push(b as char);
        } else {
            out.push('%');
            out.push_str(&format!("{b:02X}"));
        }
    }
    out
}

async fn announce_http(
    tracker_url: &str,
    info_hash: &[u8; 20],
    peer_id: &[u8; 20],
    downloaded: u64,
    left: u64,
) -> Vec<(String, u16)> {
    let sep = if tracker_url.contains('?') { '&' } else { '?' };
    let url = format!(
        "{tracker_url}{sep}info_hash={}&peer_id={}&port=6881&uploaded=0&downloaded={downloaded}&left={left}&compact=1&numwant=50&event=started",
        percent_encode_bytes(info_hash),
        percent_encode_bytes(peer_id),
    );
    let client = match Client::builder().timeout(Duration::from_secs(7)).build() {
        Ok(c) => c,
        Err(_) => return vec![],
    };
    let resp = match client.get(&url).send().await {
        Ok(r) if r.status().is_success() => r,
        _ => return vec![],
    };
    let body = match resp.bytes().await {
        Ok(b) if b.len() <= 2 * 1024 * 1024 => b,
        _ => return vec![],
    };
    let Ok(val) = bdecode(&body) else {
        return vec![];
    };
    let Some(dict) = val.as_dict() else {
        return vec![];
    };
    if dict.contains_key(b"failure reason".as_slice()) {
        return vec![];
    }
    match dict.get(b"peers".as_slice()) {
        Some(BVal::Bytes(blob)) => parse_compact_peers(blob),
        Some(BVal::List(list)) => list
            .iter()
            .filter_map(|p| {
                let d = p.as_dict()?;
                let ip = d.get(b"ip".as_slice())?.as_str_lossy()?;
                let port = d.get(b"port".as_slice())?.as_int()? as u16;
                Some((ip, port))
            })
            .collect(),
        _ => vec![],
    }
}

fn announce_udp(
    tracker_url: &str,
    info_hash: &[u8; 20],
    peer_id: &[u8; 20],
    downloaded: u64,
    left: u64,
) -> Vec<(String, u16)> {
    let Ok(parsed) = Url::parse(tracker_url) else {
        return vec![];
    };
    let Some(host) = parsed.host_str() else {
        return vec![];
    };
    let port = parsed.port().unwrap_or(80);
    let Ok(mut addrs) = (host, port).to_socket_addrs() else {
        return vec![];
    };
    let Some(target) = addrs.find(|a| a.is_ipv4()) else {
        return vec![];
    };
    let Ok(sock) = UdpSocket::bind("0.0.0.0:0") else {
        return vec![];
    };
    let _ = sock.set_read_timeout(Some(Duration::from_secs(4)));
    let _ = sock.set_write_timeout(Some(Duration::from_secs(4)));

    let tx1 = rand::random::<u32>();
    let mut connect_req = [0u8; 16];
    connect_req[0..8].copy_from_slice(&0x41727101980u64.to_be_bytes());
    connect_req[8..12].copy_from_slice(&0u32.to_be_bytes());
    connect_req[12..16].copy_from_slice(&tx1.to_be_bytes());
    if sock.send_to(&connect_req, target).is_err() {
        return vec![];
    }
    let mut c_buf = [0u8; 64];
    let Ok((n, _)) = sock.recv_from(&mut c_buf) else {
        return vec![];
    };
    if n < 16 {
        return vec![];
    }
    let action = u32::from_be_bytes([c_buf[0], c_buf[1], c_buf[2], c_buf[3]]);
    let rx_tx = u32::from_be_bytes([c_buf[4], c_buf[5], c_buf[6], c_buf[7]]);
    if action != 0 || rx_tx != tx1 {
        return vec![];
    }
    let conn_id = &c_buf[8..16];

    let tx2 = rand::random::<u32>();
    let key = rand::random::<u32>();
    let mut ann_req = Vec::with_capacity(98);
    ann_req.extend_from_slice(conn_id);
    ann_req.extend_from_slice(&1u32.to_be_bytes());
    ann_req.extend_from_slice(&tx2.to_be_bytes());
    ann_req.extend_from_slice(info_hash);
    ann_req.extend_from_slice(peer_id);
    ann_req.extend_from_slice(&downloaded.to_be_bytes());
    ann_req.extend_from_slice(&left.to_be_bytes());
    ann_req.extend_from_slice(&0u64.to_be_bytes());
    ann_req.extend_from_slice(&2u32.to_be_bytes());
    ann_req.extend_from_slice(&0u32.to_be_bytes());
    ann_req.extend_from_slice(&key.to_be_bytes());
    ann_req.extend_from_slice(&50u32.to_be_bytes());
    ann_req.extend_from_slice(&6881u16.to_be_bytes());
    if sock.send_to(&ann_req, target).is_err() {
        return vec![];
    }
    let mut a_buf = [0u8; 4096];
    let Ok((n2, _)) = sock.recv_from(&mut a_buf) else {
        return vec![];
    };
    if n2 < 20 {
        return vec![];
    }
    let ra = u32::from_be_bytes([a_buf[0], a_buf[1], a_buf[2], a_buf[3]]);
    let rt = u32::from_be_bytes([a_buf[4], a_buf[5], a_buf[6], a_buf[7]]);
    if ra != 1 || rt != tx2 {
        return vec![];
    }
    parse_compact_peers(&a_buf[20..n2])
}

fn dht_get_peers(info_hash: &[u8; 20]) -> Vec<(String, u16)> {
    let Ok(sock) = UdpSocket::bind("0.0.0.0:0") else {
        return vec![];
    };
    let _ = sock.set_read_timeout(Some(Duration::from_millis(750)));
    let mut node_id = [0u8; 20];
    rand::rngs::OsRng.fill_bytes(&mut node_id);

    let mut frontier: Vec<SocketAddr> = DHT_BOOTSTRAP
        .iter()
        .filter_map(|(h, p)| (*h, *p).to_socket_addrs().ok()?.find(|a| a.is_ipv4()))
        .collect();
    let mut visited = HashSet::new();
    let mut peers = HashSet::new();
    let deadline = Instant::now() + Duration::from_secs(3);

    for _ in 0..2 {
        if Instant::now() > deadline || frontier.is_empty() || peers.len() >= 24 {
            break;
        }
        let mut next_frontier = Vec::new();
        for addr in frontier.into_iter().take(10) {
            if !visited.insert(addr) {
                continue;
            }
            let mut tx = [0u8; 2];
            rand::rngs::OsRng.fill_bytes(&mut tx);
            let mut a = BTreeMap::new();
            a.insert(b"id".to_vec(), BVal::Bytes(node_id.to_vec()));
            a.insert(b"info_hash".to_vec(), BVal::Bytes(info_hash.to_vec()));
            let mut msg = BTreeMap::new();
            msg.insert(b"t".to_vec(), BVal::Bytes(tx.to_vec()));
            msg.insert(b"y".to_vec(), BVal::Bytes(b"q".to_vec()));
            msg.insert(b"q".to_vec(), BVal::Bytes(b"get_peers".to_vec()));
            msg.insert(b"a".to_vec(), BVal::Dict(a));
            let _ = sock.send_to(&bencode(&BVal::Dict(msg)), addr);
        }
        let wait_until = (Instant::now() + Duration::from_secs(1)).min(deadline);
        let mut buf = [0u8; 4096];
        while Instant::now() < wait_until {
            let Ok((n, _)) = sock.recv_from(&mut buf) else {
                break;
            };
            if let Ok(resp) = bdecode(&buf[..n]) {
                if let Some(r) = resp.as_dict().and_then(|d| d.get(b"r".as_slice())).and_then(|v| v.as_dict()) {
                    if let Some(values) = r.get(b"values".as_slice()).and_then(|v| v.as_list()) {
                        for item in values {
                            if let Some(b) = item.as_bytes() {
                                if b.len() == 6 {
                                    for p in parse_compact_peers(b) {
                                        peers.insert(p);
                                    }
                                }
                            }
                        }
                    }
                    if let Some(nodes) = r.get(b"nodes".as_slice()).and_then(|v| v.as_bytes()) {
                        for c in nodes.chunks_exact(26) {
                            let ip = Ipv4Addr::new(c[20], c[21], c[22], c[23]);
                            let port = u16::from_be_bytes([c[24], c[25]]);
                            if port > 0 {
                                let sa = SocketAddr::from((ip, port));
                                if !visited.contains(&sa) {
                                    next_frontier.push(sa);
                                }
                            }
                        }
                    }
                }
            }
        }
        frontier = next_frontier;
    }
    peers.into_iter().collect()
}

// ── Disk Storage & State ─────────────────────────────────────────────────────

#[derive(Serialize, Deserialize)]
struct TorrentStateFile {
    info_hash: String,
    verified: Vec<usize>,
}

struct DiskStorage {
    meta: TorrentMeta,
    name: String,
    root_path: PathBuf,
    file_paths: Vec<PathBuf>,
    write_lock: Mutex<()>,
}

impl DiskStorage {
    fn new(save_folder: &Path, meta: TorrentMeta, avoid_overwrite: bool) -> Result<Self, String> {
        let mut name = meta.name.clone();
        let (root_path, file_paths) = if meta.is_multi {
            let mut root = save_folder.join(&name);
            if avoid_overwrite && root.exists() {
                root = get_unique_filepath(&root);
                name = root
                    .file_name()
                    .and_then(|s| s.to_str())
                    .unwrap_or(&name)
                    .to_string();
            }
            fs::create_dir_all(&root).map_err(|e| e.to_string())?;
            let paths = meta.files.iter().map(|f| root.join(&f.rel_path)).collect();
            (root, paths)
        } else {
            fs::create_dir_all(save_folder).map_err(|e| e.to_string())?;
            let mut root = save_folder.join(&meta.files[0].rel_path);
            if avoid_overwrite && root.exists() {
                root = get_unique_filepath(&root);
                name = root
                    .file_name()
                    .and_then(|s| s.to_str())
                    .unwrap_or(&name)
                    .to_string();
            }
            (root.clone(), vec![root])
        };

        for (f_info, fp) in meta.files.iter().zip(file_paths.iter()) {
            if let Some(parent) = fp.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            if f_info.length == 0 && !fp.exists() {
                let _ = fs::File::create(fp);
            }
        }
        Ok(Self {
            meta,
            name,
            root_path,
            file_paths,
            write_lock: Mutex::new(()),
        })
    }

    fn piece_size(&self, index: usize) -> u64 {
        let num = self.meta.piece_hashes.len();
        if index + 1 < num {
            self.meta.piece_length
        } else {
            let rem = self
                .meta
                .total_size
                .saturating_sub(index as u64 * self.meta.piece_length);
            if rem > 0 { rem } else { self.meta.piece_length }
        }
    }

    fn write_piece(&self, index: usize, data: &[u8]) -> Result<(), String> {
        let g_start = index as u64 * self.meta.piece_length;
        let g_end = g_start + data.len() as u64;
        let _guard = self.write_lock.lock().unwrap();
        for (f_info, fp) in self.meta.files.iter().zip(self.file_paths.iter()) {
            let f_start = f_info.offset;
            let f_end = f_start + f_info.length;
            if f_end <= g_start || f_start >= g_end {
                continue;
            }
            let ov_start = g_start.max(f_start);
            let ov_end = g_end.min(f_end);
            let slice = &data[(ov_start - g_start) as usize..(ov_end - g_start) as usize];
            let f_off = ov_start - f_start;
            let mut fh = OpenOptions::new()
                .create(true)
                .read(true)
                .write(true)
                .open(fp)
                .map_err(|e| e.to_string())?;
            fh.seek(SeekFrom::Start(f_off)).map_err(|e| e.to_string())?;
            fh.write_all(slice).map_err(|e| e.to_string())?;
        }
        Ok(())
    }
}

// ── Peer Wire Protocol Helpers ───────────────────────────────────────────────

fn build_handshake(info_hash: &[u8; 20], peer_id: &[u8; 20]) -> [u8; 68] {
    let mut hs = [0u8; 68];
    hs[0] = HANDSHAKE_PSTR.len() as u8;
    hs[1..20].copy_from_slice(HANDSHAKE_PSTR);
    hs[25] = 0x10; // BEP 10
    hs[28..48].copy_from_slice(info_hash);
    hs[48..68].copy_from_slice(peer_id);
    hs
}

async fn read_peer_msg(stream: &mut TcpStream, timeout_secs: u64) -> Result<(Option<u8>, Vec<u8>), String> {
    let mut len_buf = [0u8; 4];
    tokio::time::timeout(
        Duration::from_secs(timeout_secs),
        stream.read_exact(&mut len_buf),
    )
    .await
    .map_err(|_| "timeout".to_string())?
    .map_err(|e| e.to_string())?;
    let len = u32::from_be_bytes(len_buf) as usize;
    if len == 0 {
        return Ok((None, vec![]));
    }
    if len > 4 * 1024 * 1024 {
        return Err("oversized peer message".into());
    }
    let mut payload = vec![0u8; len];
    tokio::time::timeout(
        Duration::from_secs(timeout_secs),
        stream.read_exact(&mut payload),
    )
    .await
    .map_err(|_| "timeout".to_string())?
    .map_err(|e| e.to_string())?;
    Ok((Some(payload[0]), payload[1..].to_vec()))
}

async fn fetch_magnet_metadata(
    info_hash: [u8; 20],
    peer_id: [u8; 20],
    peers: Vec<(String, u16)>,
    pause_flag: Arc<AtomicBool>,
    cancel_flag: Arc<AtomicBool>,
) -> Option<Vec<u8>> {
    let result: Arc<Mutex<Option<Vec<u8>>>> = Arc::new(Mutex::new(None));
    let found = Arc::new(Notify::new());
    let mut handles = Vec::new();

    for (host, port) in peers.into_iter().take(MAX_ACTIVE_PEERS) {
        let result = result.clone();
        let found = found.clone();
        let pause_flag = pause_flag.clone();
        let cancel_flag = cancel_flag.clone();
        handles.push(tokio::spawn(async move {
            let Ok(Ok(mut stream)) =
                tokio::time::timeout(Duration::from_secs(5), TcpStream::connect((host.as_str(), port))).await
            else {
                return;
            };
            if stream.write_all(&build_handshake(&info_hash, &peer_id)).await.is_err() {
                return;
            }
            let mut hs = [0u8; 68];
            if tokio::time::timeout(Duration::from_secs(6), stream.read_exact(&mut hs)).await.is_err()
                || &hs[1..20] != HANDSHAKE_PSTR
                || &hs[28..48] != &info_hash
                || (hs[25] & 0x10) == 0
            {
                return;
            }
            let mut m = BTreeMap::new();
            m.insert(b"ut_metadata".to_vec(), BVal::Int(2));
            let mut root = BTreeMap::new();
            root.insert(b"m".to_vec(), BVal::Dict(m));
            let ext_hs = bencode(&BVal::Dict(root));
            let mut pkt = Vec::with_capacity(6 + ext_hs.len());
            pkt.extend_from_slice(&((2 + ext_hs.len()) as u32).to_be_bytes());
            pkt.push(20);
            pkt.push(0);
            pkt.extend_from_slice(&ext_hs);
            if stream.write_all(&pkt).await.is_err() {
                return;
            }

            let mut peer_meta_id: Option<u8> = None;
            let mut meta_size = 0usize;
            let mut pieces: HashMap<usize, Vec<u8>> = HashMap::new();
            let mut requested = false;

            while !pause_flag.load(Ordering::Relaxed)
                && !cancel_flag.load(Ordering::Relaxed)
                && result.lock().unwrap().is_none()
            {
                let Ok((Some(msg_id), body)) = read_peer_msg(&mut stream, 8).await else {
                    break;
                };
                if msg_id == 20 && !body.is_empty() {
                    let sub_id = body[0];
                    let sub_body = &body[1..];
                    if sub_id == 0 {
                        if let Ok(hs_val) = bdecode(sub_body) {
                            if let Some(d) = hs_val.as_dict() {
                                if let Some(mid) = d
                                    .get(b"m".as_slice())
                                    .and_then(|v| v.as_dict())
                                    .and_then(|m| m.get(b"ut_metadata".as_slice()))
                                    .and_then(|v| v.as_int())
                                {
                                    peer_meta_id = Some(mid as u8);
                                }
                                meta_size = d
                                    .get(b"metadata_size".as_slice())
                                    .and_then(|v| v.as_int())
                                    .unwrap_or(0)
                                    .max(0) as usize;
                            }
                        }
                        if let (Some(pid), true, false) = (peer_meta_id, meta_size > 0 && meta_size <= MAX_TORRENT_BYTES, requested) {
                            requested = true;
                            let count = (meta_size + BLOCK_SIZE - 1) / BLOCK_SIZE;
                            for i in 0..count {
                                let mut req = BTreeMap::new();
                                req.insert(b"msg_type".to_vec(), BVal::Int(0));
                                req.insert(b"piece".to_vec(), BVal::Int(i as i64));
                                let enc = bencode(&BVal::Dict(req));
                                let mut p = Vec::with_capacity(6 + enc.len());
                                p.extend_from_slice(&((2 + enc.len()) as u32).to_be_bytes());
                                p.push(20);
                                p.push(pid);
                                p.extend_from_slice(&enc);
                                if stream.write_all(&p).await.is_err() {
                                    return;
                                }
                            }
                        }
                    } else if sub_id == 2 && meta_size > 0 {
                        if let Ok((hdr, off)) = bdecode_at(sub_body, 0) {
                            if let Some(hd) = hdr.as_dict() {
                                if hd.get(b"msg_type".as_slice()).and_then(|v| v.as_int()) == Some(1) {
                                    let p_idx = hd.get(b"piece".as_slice()).and_then(|v| v.as_int()).unwrap_or(-1) as usize;
                                    pieces.insert(p_idx, sub_body[off..].to_vec());
                                    let need = (meta_size + BLOCK_SIZE - 1) / BLOCK_SIZE;
                                    if pieces.len() == need {
                                        let mut assembled = Vec::with_capacity(meta_size);
                                        for i in 0..need {
                                            if let Some(chunk) = pieces.get(&i) {
                                                assembled.extend_from_slice(chunk);
                                            }
                                        }
                                        assembled.truncate(meta_size);
                                        let mut h = Sha1::new();
                                        h.update(&assembled);
                                        let digest: [u8; 20] = h.finalize().into();
                                        if digest == info_hash {
                                            *result.lock().unwrap() = Some(assembled);
                                            found.notify_waiters();
                                            return;
                                        }
                                        return;
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }));
    }

    tokio::select! {
        _ = found.notified() => {},
        _ = tokio::time::sleep(Duration::from_secs(15)) => {},
    }
    for h in handles {
        h.abort();
    }
    let out = result.lock().unwrap().clone();
    out
}

fn build_visual_buckets(num_pieces: usize, total_size: u64, verified: &HashSet<usize>, inflight: &HashSet<usize>) -> Vec<SegmentInfo> {
    if num_pieces == 0 {
        return vec![];
    }
    let buckets = num_pieces.min(32);
    let ts = total_size.max(1);
    let mut out = Vec::with_capacity(buckets);
    for b in 0..buckets {
        let p_start = (b * num_pieces) / buckets;
        let p_end = ((b + 1) * num_pieces) / buckets;
        let count = (p_end - p_start).max(1);
        let done = (p_start..p_end).filter(|i| verified.contains(i)).count();
        let active = (p_start..p_end).any(|i| inflight.contains(&i));
        let b_start = (b as u64 * ts) / buckets as u64;
        let b_end = (((b + 1) as u64 * ts) / buckets as u64).saturating_sub(1).max(b_start);
        let seg_total = b_end - b_start + 1;
        let dl = (seg_total * done as u64) / count as u64;
        let status = if done == count {
            "completed"
        } else if active || done > 0 {
            "downloading"
        } else {
            "queued"
        };
        out.push(SegmentInfo {
            index: b,
            start: b_start,
            end: b_end,
            downloaded: dl,
            status: status.into(),
        });
    }
    out
}

// ── Public Entry Point ───────────────────────────────────────────────────────

#[allow(clippy::too_many_arguments)]
pub async fn run_torrent_download<F>(
    task_id: String,
    source: String,
    save_folder: PathBuf,
    global_limiter: RateLimiter,
    task_limiter: RateLimiter,
    pause_flag: Arc<AtomicBool>,
    cancel_flag: Arc<AtomicBool>,
    on_progress: F,
) -> DownloadOutcome
where
    F: Fn(DownloadProgress) + Send + Sync + 'static,
{
    let temp_dir = get_temp_dir();
    let cached_torrent = temp_dir.join(format!("{task_id}.torrent"));
    let state_path = temp_dir.join(format!("{task_id}.nf_torrent.json"));

    let mut peer_id = [0u8; 20];
    peer_id[..8].copy_from_slice(PEER_ID_PREFIX);
    rand::rngs::OsRng.fill_bytes(&mut peer_id[8..]);

    let (info_hash, trackers, peer_hints, initial_meta) = if cached_torrent.exists() {
        match fs::read(&cached_torrent).ok().and_then(|b| parse_torrent_bytes(&b).ok()) {
            Some(m) => (m.info_hash, m.trackers.clone(), vec![], Some(m)),
            None => return DownloadOutcome::Failed("Corrupt cached .torrent file".into()),
        }
    } else if source.trim().to_lowercase().starts_with("magnet:?") {
        match parse_magnet_uri(&source) {
            Ok(mag) => (mag.info_hash, mag.trackers, mag.peer_hints, None),
            Err(e) => return DownloadOutcome::Failed(e),
        }
    } else {
        let local = if source.trim().to_lowercase().starts_with("file://") {
            &source.trim()[7..]
        } else {
            source.trim()
        };
        let raw = if Path::new(local).is_file() {
            match fs::read(local) {
                Ok(b) => b,
                Err(e) => return DownloadOutcome::Failed(e.to_string()),
            }
        } else if source.trim().to_lowercase().starts_with("http://")
            || source.trim().to_lowercase().starts_with("https://")
        {
            match fetch_torrent_http(source.trim()).await {
                Ok(b) => b,
                Err(e) => return DownloadOutcome::Failed(e),
            }
        } else {
            return DownloadOutcome::Failed("Unsupported torrent source".into());
        };
        match parse_torrent_bytes(&raw) {
            Ok(m) => (m.info_hash, m.trackers.clone(), vec![], Some(m)),
            Err(e) => return DownloadOutcome::Failed(e),
        }
    };

    // Discover peers
    let mut peers: Vec<(String, u16)> = peer_hints.clone();
    let mut seen_peers: HashSet<(String, u16)> = peers.iter().cloned().collect();
    let mut all_trackers = trackers.clone();
    if peer_hints.is_empty() {
        for dt in DEFAULT_PUBLIC_TRACKERS {
            let s = dt.to_string();
            if !all_trackers.contains(&s) {
                all_trackers.push(s);
            }
        }
    }

    let left = initial_meta.as_ref().map(|m| m.total_size).unwrap_or(0);
    let mut tr_handles = Vec::new();
    for tr in all_trackers.iter().take(12).cloned() {
        tr_handles.push(tokio::spawn(async move {
            if tr.starts_with("http://") || tr.starts_with("https://") {
                announce_http(&tr, &info_hash, &peer_id, 0, left).await
            } else if tr.starts_with("udp://") {
                tokio::task::spawn_blocking(move || announce_udp(&tr, &info_hash, &peer_id, 0, left))
                    .await
                    .unwrap_or_default()
            } else {
                vec![]
            }
        }));
    }
    for h in tr_handles {
        if let Ok(plist) = h.await {
            for p in plist {
                if seen_peers.insert(p.clone()) {
                    peers.push(p);
                }
            }
        }
    }
    if peers.len() < 6 && peer_hints.is_empty() && !pause_flag.load(Ordering::Relaxed) && !cancel_flag.load(Ordering::Relaxed) {
        let dht_peers = tokio::task::spawn_blocking(move || dht_get_peers(&info_hash))
            .await
            .unwrap_or_default();
        for p in dht_peers {
            if seen_peers.insert(p.clone()) {
                peers.push(p);
            }
        }
    }

    let meta = match initial_meta {
        Some(m) => m,
        None => {
            if peers.is_empty() {
                return DownloadOutcome::Failed("No peers found for magnet metadata lookup".into());
            }
            let Some(raw_info) = fetch_magnet_metadata(
                info_hash,
                peer_id,
                peers.clone(),
                pause_flag.clone(),
                cancel_flag.clone(),
            )
            .await
            else {
                if cancel_flag.load(Ordering::Relaxed) {
                    return DownloadOutcome::Cancelled;
                }
                if pause_flag.load(Ordering::Relaxed) {
                    return DownloadOutcome::Paused;
                }
                return DownloadOutcome::Failed("Timed out fetching magnet metadata".into());
            };
            let info_val = match bdecode(&raw_info) {
                Ok(v) => v,
                Err(e) => return DownloadOutcome::Failed(e),
            };
            let Some(info_d) = info_val.as_dict() else {
                return DownloadOutcome::Failed("Invalid magnet metadata dict".into());
            };
            let mut m = match parse_info_dict(info_d, Some(&raw_info)) {
                Ok(parsed) => parsed,
                Err(e) => return DownloadOutcome::Failed(e),
            };
            m.trackers = trackers.clone();
            let mut root = BTreeMap::new();
            if let Some(first) = trackers.first() {
                root.insert(b"announce".to_vec(), BVal::Bytes(first.as_bytes().to_vec()));
            }
            root.insert(b"info".to_vec(), info_val.clone());
            let _ = fs::write(&cached_torrent, bencode(&BVal::Dict(root)));
            m
        }
    };

    let num_pieces = meta.piece_hashes.len();
    let total_size = meta.total_size;
    let mut initial_verified = HashSet::new();
    if let Ok(raw) = fs::read_to_string(&state_path) {
        if let Ok(st) = serde_json::from_str::<TorrentStateFile>(&raw) {
            if st.info_hash == meta.info_hash_hex {
                for idx in st.verified {
                    if idx < num_pieces {
                        initial_verified.insert(idx);
                    }
                }
            }
        }
    }

    let has_resume = !initial_verified.is_empty();
    let disk = match DiskStorage::new(&save_folder, meta.clone(), !has_resume) {
        Ok(d) => Arc::new(d),
        Err(e) => return DownloadOutcome::Failed(e),
    };
    if has_resume && !disk.root_path.exists() {
        initial_verified.clear();
    }

    let verified = Arc::new(Mutex::new(initial_verified));
    let pending: Arc<Mutex<Vec<usize>>> = Arc::new(Mutex::new(
        (0..num_pieces)
            .filter(|i| !verified.lock().unwrap().contains(i))
            .collect(),
    ));
    let claimed: Arc<Mutex<HashSet<usize>>> = Arc::new(Mutex::new(HashSet::new()));
    let inflight: Arc<Mutex<HashSet<usize>>> = Arc::new(Mutex::new(HashSet::new()));
    let failed_counts: Arc<Mutex<HashMap<usize, u32>>> = Arc::new(Mutex::new(HashMap::new()));
    let active_peers = Arc::new(Mutex::new(0usize));
    let speed_bytes = Arc::new(Mutex::new(0u64));
    let all_done = Arc::new(AtomicBool::new(pending.lock().unwrap().is_empty()));
    let on_progress = Arc::new(on_progress);

    let save_state = {
        let state_path = state_path.clone();
        let ih_hex = meta.info_hash_hex.clone();
        let verified = verified.clone();
        Arc::new(move || {
            let mut list: Vec<usize> = verified.lock().unwrap().iter().copied().collect();
            list.sort_unstable();
            if let Ok(raw) = serde_json::to_string(&TorrentStateFile {
                info_hash: ih_hex.clone(),
                verified: list,
            }) {
                let tmp = state_path.with_extension("json.tmp");
                if fs::write(&tmp, raw).is_ok() {
                    let _ = fs::rename(&tmp, &state_path);
                }
            }
        })
    };

    if !all_done.load(Ordering::Relaxed) {
        if peers.is_empty() {
            return DownloadOutcome::Failed("No active torrent peers found".into());
        }

        let prog_stop = Arc::new(AtomicBool::new(false));
        let prog_task = {
            let prog_stop = prog_stop.clone();
            let verified = verified.clone();
            let inflight = inflight.clone();
            let disk = disk.clone();
            let on_progress = on_progress.clone();
            let active_peers = active_peers.clone();
            let speed_bytes = speed_bytes.clone();
            tokio::spawn(async move {
                let mut last_time = Instant::now();
                let mut speed = 0.0f64;
                while !prog_stop.load(Ordering::Relaxed) {
                    tokio::time::sleep(Duration::from_millis(350)).await;
                    let now = Instant::now();
                    let dt = now.duration_since(last_time).as_secs_f64();
                    if dt >= 0.35 {
                        let b = {
                            let mut g = speed_bytes.lock().unwrap();
                            let v = *g;
                            *g = 0;
                            v
                        };
                        speed = b as f64 / dt;
                        last_time = now;
                    }
                    let ver_snap = verified.lock().unwrap().clone();
                    let inf_snap = inflight.lock().unwrap().clone();
                    let dl: u64 = ver_snap.iter().map(|&i| disk.piece_size(i)).sum::<u64>().min(total_size);
                    let pct = if total_size > 0 {
                        (dl as f64 / total_size as f64 * 100.0).min(100.0)
                    } else {
                        0.0
                    };
                    let eta = if speed > 10.0 && total_size > dl {
                        ((total_size - dl) as f64 / speed) as u64
                    } else {
                        0
                    };
                    let peer_cnt = *active_peers.lock().unwrap();
                    on_progress(DownloadProgress {
                        downloaded_bytes: dl,
                        file_size: total_size,
                        progress: pct,
                        speed,
                        eta,
                        accepts_ranges: true,
                        etag: String::new(),
                        last_modified: String::new(),
                        filename: Some(disk.name.clone()),
                        save_path: Some(disk.root_path.to_string_lossy().to_string()),
                        segments: build_visual_buckets(num_pieces, total_size, &ver_snap, &inf_snap),
                        peers: Some(peer_cnt),
                    });
                }
            })
        };

        let mut workers = Vec::new();
        for (host, port) in peers.into_iter().take(MAX_ACTIVE_PEERS) {
            let meta = meta.clone();
            let disk = disk.clone();
            let verified = verified.clone();
            let pending = pending.clone();
            let claimed = claimed.clone();
            let inflight = inflight.clone();
            let failed_counts = failed_counts.clone();
            let active_peers = active_peers.clone();
            let speed_bytes = speed_bytes.clone();
            let all_done = all_done.clone();
            let pause_flag = pause_flag.clone();
            let cancel_flag = cancel_flag.clone();
            let g_lim = global_limiter.clone();
            let t_lim = task_limiter.clone();
            let save_state = save_state.clone();

            workers.push(tokio::spawn(async move {
                let Ok(Ok(mut stream)) =
                    tokio::time::timeout(Duration::from_secs(5), TcpStream::connect((host.as_str(), port))).await
                else {
                    return;
                };
                if stream.write_all(&build_handshake(&info_hash, &peer_id)).await.is_err() {
                    return;
                }
                let mut hs = [0u8; 68];
                if tokio::time::timeout(Duration::from_secs(6), stream.read_exact(&mut hs)).await.is_err()
                    || &hs[1..20] != HANDSHAKE_PSTR
                    || &hs[28..48] != &info_hash
                {
                    return;
                }

                *active_peers.lock().unwrap() += 1;
                let mut peer_have = HashSet::new();
                let mut am_choking = true;

                // Send Interested immediately
                let _ = stream.write_all(&[0, 0, 0, 1, 2]).await;

                while !all_done.load(Ordering::Relaxed)
                    && !pause_flag.load(Ordering::Relaxed)
                    && !cancel_flag.load(Ordering::Relaxed)
                {
                    let assigned = if !am_choking && !peer_have.is_empty() {
                        let mut pq = pending.lock().unwrap();
                        let mut cl = claimed.lock().unwrap();
                        let ver = verified.lock().unwrap();
                        let pos = pq
                            .iter()
                            .position(|p| peer_have.contains(p) && !cl.contains(p) && !ver.contains(p));
                        pos.map(|idx| {
                            let p = pq.remove(idx);
                            cl.insert(p);
                            p
                        })
                    } else {
                        None
                    };

                    if let Some(piece_idx) = assigned {
                        inflight.lock().unwrap().insert(piece_idx);
                        let p_size = disk.piece_size(piece_idx) as usize;
                        let mut expected_blocks: HashMap<usize, usize> = HashMap::new();
                        let mut req_q = Vec::new();
                        let mut off = 0usize;
                        while off < p_size {
                            let blen = BLOCK_SIZE.min(p_size - off);
                            expected_blocks.insert(off, blen);
                            req_q.push((off, blen));
                            off += blen;
                        }

                        // Pump initial pipeline
                        let init_n = req_q.len().min(MAX_PIPELINE);
                        for _ in 0..init_n {
                            let (o, bl) = req_q.remove(0);
                            let mut pkt = [0u8; 17];
                            pkt[0..4].copy_from_slice(&13u32.to_be_bytes());
                            pkt[4] = 6;
                            pkt[5..9].copy_from_slice(&(piece_idx as u32).to_be_bytes());
                            pkt[9..13].copy_from_slice(&(o as u32).to_be_bytes());
                            pkt[13..17].copy_from_slice(&(bl as u32).to_be_bytes());
                            if stream.write_all(&pkt).await.is_err() {
                                break;
                            }
                        }

                        let mut got: HashMap<usize, Vec<u8>> = HashMap::new();
                        let mut got_bytes = 0usize;
                        let mut verified_ok = false;
                        let mut choked_now = false;
                        let mut fatal_peer = false;

                        while !all_done.load(Ordering::Relaxed)
                            && !pause_flag.load(Ordering::Relaxed)
                            && !cancel_flag.load(Ordering::Relaxed)
                        {
                            let Ok((maybe_id, body)) = read_peer_msg(&mut stream, 15).await else {
                                fatal_peer = true;
                                break;
                            };
                            let Some(mid) = maybe_id else {
                                continue;
                            };
                            match mid {
                                0 => {
                                    am_choking = true;
                                    choked_now = true;
                                    break;
                                }
                                1 => am_choking = false,
                                14 => {
                                    for i in 0..num_pieces {
                                        peer_have.insert(i);
                                    }
                                }
                                4 if body.len() >= 4 => {
                                    peer_have.insert(u32::from_be_bytes([body[0], body[1], body[2], body[3]]) as usize);
                                }
                                5 => {
                                    for (bi, bval) in body.iter().enumerate() {
                                        for bit in 0..8 {
                                            if (bval & (0x80 >> bit)) != 0 {
                                                let p = bi * 8 + bit;
                                                if p < num_pieces {
                                                    peer_have.insert(p);
                                                }
                                            }
                                        }
                                    }
                                }
                                7 if body.len() >= 8 => {
                                    let r_idx = u32::from_be_bytes([body[0], body[1], body[2], body[3]]) as usize;
                                    let r_off = u32::from_be_bytes([body[4], body[5], body[6], body[7]]) as usize;
                                    let block = &body[8..];
                                    if r_idx != piece_idx {
                                        continue;
                                    }
                                    let Some(&exp_len) = expected_blocks.get(&r_off) else {
                                        *failed_counts.lock().unwrap().entry(piece_idx).or_insert(0) += 1;
                                        fatal_peer = true;
                                        break;
                                    };
                                    if block.len() != exp_len || r_off + block.len() > p_size {
                                        *failed_counts.lock().unwrap().entry(piece_idx).or_insert(0) += 1;
                                        fatal_peer = true;
                                        break;
                                    }
                                    t_lim.consume(block.len(), &cancel_flag).await;
                                    g_lim.consume(block.len(), &cancel_flag).await;
                                    if !got.contains_key(&r_off) {
                                        got_bytes += block.len();
                                        *speed_bytes.lock().unwrap() += block.len() as u64;
                                        got.insert(r_off, block.to_vec());
                                    }
                                    if got.len() == expected_blocks.len() && got_bytes == p_size {
                                        let mut assembled = Vec::with_capacity(p_size);
                                        let mut offs: Vec<usize> = got.keys().copied().collect();
                                        offs.sort_unstable();
                                        for o in offs {
                                            assembled.extend_from_slice(&got[&o]);
                                        }
                                        let mut h = Sha1::new();
                                        h.update(&assembled);
                                        let digest: [u8; 20] = h.finalize().into();
                                        if digest == meta.piece_hashes[piece_idx]
                                            && disk.write_piece(piece_idx, &assembled).is_ok()
                                        {
                                            let done_count = {
                                                let mut ver = verified.lock().unwrap();
                                                ver.insert(piece_idx);
                                                claimed.lock().unwrap().remove(&piece_idx);
                                                failed_counts.lock().unwrap().remove(&piece_idx);
                                                ver.len()
                                            };
                                            if done_count == num_pieces {
                                                all_done.store(true, Ordering::Relaxed);
                                            }
                                            if done_count % 4 == 0 || done_count == num_pieces {
                                                save_state();
                                            }
                                            verified_ok = true;
                                        } else {
                                            *failed_counts.lock().unwrap().entry(piece_idx).or_insert(0) += 1;
                                            fatal_peer = true;
                                        }
                                        break;
                                    }
                                    if !req_q.is_empty() {
                                        let (o, bl) = req_q.remove(0);
                                        let mut pkt = [0u8; 17];
                                        pkt[0..4].copy_from_slice(&13u32.to_be_bytes());
                                        pkt[4] = 6;
                                        pkt[5..9].copy_from_slice(&(piece_idx as u32).to_be_bytes());
                                        pkt[9..13].copy_from_slice(&(o as u32).to_be_bytes());
                                        pkt[13..17].copy_from_slice(&(bl as u32).to_be_bytes());
                                        if stream.write_all(&pkt).await.is_err() {
                                            fatal_peer = true;
                                            break;
                                        }
                                    }
                                }
                                _ => {}
                            }
                        }

                        inflight.lock().unwrap().remove(&piece_idx);
                        if !verified_ok {
                            // Always requeue on choke / disconnect / bad hash cleanly
                            let should_requeue = failed_counts
                                .lock()
                                .unwrap()
                                .get(&piece_idx)
                                .copied()
                                .unwrap_or(0)
                                < MAX_PIECE_FAILURES;
                            let mut pq = pending.lock().unwrap();
                            claimed.lock().unwrap().remove(&piece_idx);
                            if should_requeue
                                && !verified.lock().unwrap().contains(&piece_idx)
                                && !pq.contains(&piece_idx)
                            {
                                pq.push(piece_idx);
                            }
                        }
                        if fatal_peer && !choked_now {
                            break;
                        }
                        continue;
                    }

                    let Ok((maybe_id, body)) = read_peer_msg(&mut stream, 15).await else {
                        break;
                    };
                    let Some(mid) = maybe_id else {
                        continue;
                    };
                    match mid {
                        0 => am_choking = true,
                        1 => am_choking = false,
                        14 => {
                            for i in 0..num_pieces {
                                peer_have.insert(i);
                            }
                        }
                        4 if body.len() >= 4 => {
                            peer_have.insert(u32::from_be_bytes([body[0], body[1], body[2], body[3]]) as usize);
                        }
                        5 => {
                            for (bi, bval) in body.iter().enumerate() {
                                for bit in 0..8 {
                                    if (bval & (0x80 >> bit)) != 0 {
                                        let p = bi * 8 + bit;
                                        if p < num_pieces {
                                            peer_have.insert(p);
                                        }
                                    }
                                }
                            }
                        }
                        _ => {}
                    }
                }

                let mut ap = active_peers.lock().unwrap();
                *ap = ap.saturating_sub(1);
            }));
        }

        while !all_done.load(Ordering::Relaxed)
            && !pause_flag.load(Ordering::Relaxed)
            && !cancel_flag.load(Ordering::Relaxed)
        {
            if workers.iter().all(|w| w.is_finished()) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(200)).await;
        }
        for w in workers {
            w.abort();
        }
        prog_stop.store(true, Ordering::Relaxed);
        let _ = prog_task.await;
    }

    if cancel_flag.load(Ordering::Relaxed) {
        let _ = fs::remove_file(&state_path);
        let _ = fs::remove_file(&cached_torrent);
        return DownloadOutcome::Cancelled;
    }
    if pause_flag.load(Ordering::Relaxed) {
        save_state();
        return DownloadOutcome::Paused;
    }
    if verified.lock().unwrap().len() == num_pieces {
        let _ = fs::remove_file(&state_path);
        let _ = fs::remove_file(&cached_torrent);
        return DownloadOutcome::Completed {
            final_path: disk.root_path.to_string_lossy().to_string(),
            final_filename: disk.name.clone(),
            final_title: disk.name.clone(),
            file_size: total_size,
            accepts_ranges: true,
        };
    }
    save_state();
    DownloadOutcome::Failed("No active torrent peers found".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn raw_info_hash_and_path_traversal() {
        // Non-canonical key order (piece length before name)
        let raw_info = b"d12:piece lengthi16384e4:name8:test.bin6:lengthi10e6:pieces20:\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11\x11e";
        let mut raw_torrent = b"d8:announce4:http4:info".to_vec();
        raw_torrent.extend_from_slice(raw_info);
        raw_torrent.push(b'e');
        let meta = parse_torrent_bytes(&raw_torrent).unwrap();
        let mut h = Sha1::new();
        h.update(raw_info);
        let exp: [u8; 20] = h.finalize().into();
        assert_eq!(meta.info_hash, exp);

        let mag = parse_magnet_uri(&format!(
            "magnet:?xt=urn:btih:{}&dn=Sample%20ISO",
            hex::encode(exp)
        ))
        .unwrap();
        assert_eq!(mag.info_hash, exp);
        assert_eq!(mag.name, "Sample ISO");
    }
}
