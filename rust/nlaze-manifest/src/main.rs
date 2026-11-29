//! nlaze-manifest — root-owned integrity manifest for NLaze (design §3, §8bis).
//!
//! Two Ed25519 signatures, BOTH mandatory (AND logic). Either fails => the
//! daemon refuses to run and the failure is logged.
//!
//!   * upstream key  : "this NLaze is by me / approved by me" (provenance).
//!                     Signs the artifact digests at RELEASE time. Private key
//!                     never ships.
//!   * machine key   : "this installed NLaze is untampered" (local integrity).
//!                     Generated per machine at install; signs the local
//!                     manifest. Private key root-only, 0600.
//!
//! Harness code (small, root-owned) is BLAKE3-hashed and re-checked at EVERY
//! boot. Weights (large) are hashed ONCE at update; boot verifies the signature
//! over the stored digest (~ms), not a full re-hash.
//!
//! Subcommands:
//!   gen-keys     generate machine (and release upstream) keypairs
//!   sign-release sign artifact digests with the upstream key (release pipeline)
//!   update       recompute manifest after install/upgrade (root package hook)
//!   verify       boot-time verification; prints JSON, never panics
//!
//! Defaults are overridable via env vars so sandboxed tests never touch /usr or
//! /var: NLAZE_HARNESS_ROOT, NLAZE_STATE_DIR, NLAZE_WEIGHTS, NLAZE_UPSTREAM_PUB.

use std::collections::BTreeMap;
use std::fs;
use std::io::Read;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

use ed25519_dalek::{Signature, Signer, SigningKey, Verifier, VerifyingKey};
use serde_json::{json, Value};

fn hex(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push_str(&format!("{:02x}", b));
    }
    s
}

fn unhex(s: &str) -> Result<Vec<u8>, String> {
    if s.len() % 2 != 0 {
        return Err("odd hex length".into());
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).map_err(|e| e.to_string()))
        .collect()
}

fn blake3_file(path: &Path) -> Result<String, String> {
    let mut f = fs::File::open(path).map_err(|e| format!("{}: {}", path.display(), e))?;
    let mut hasher = blake3::Hasher::new();
    let mut buf = [0u8; 1 << 16];
    loop {
        let n = f.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex(hasher.finalize().as_bytes()))
}

/// Hash every regular file under `root`, excluding weights/state. Relative
/// POSIX paths, sorted (BTreeMap) for deterministic signing.
fn hash_harness(root: &Path) -> Result<BTreeMap<String, String>, String> {
    let mut out = BTreeMap::new();
    fn walk(dir: &Path, base: &Path, out: &mut BTreeMap<String, String>) -> Result<(), String> {
        let entries = fs::read_dir(dir).map_err(|e| format!("{}: {}", dir.display(), e))?;
        let mut paths: Vec<PathBuf> = entries
            .filter_map(|e| e.ok().map(|e| e.path()))
            .collect();
        paths.sort();
        for p in paths {
            if p.is_dir() {
                let name = p.file_name().unwrap_or_default().to_string_lossy();
                if name == "__pycache__" || name == "target" {
                    continue;
                }
                walk(&p, base, out)?;
            } else if p.is_file() {
                let rel = p
                    .strip_prefix(base)
                    .unwrap_or(&p)
                    .to_string_lossy()
                    .replace('\\', "/");
                out.insert(rel, blake3_file(&p)?);
            }
        }
        Ok(())
    }
    walk(root, root, &mut out)?;
    Ok(out)
}

fn artifacts_value(harness: &BTreeMap<String, String>, weights: &str) -> Value {
    json!({ "harness": harness, "weights": { "model.safetensors": weights } })
}

fn canonical(v: &Value) -> String {
    serde_json::to_string(v).expect("serializable")
}

fn read_key(path: &Path, len: usize) -> Result<Vec<u8>, String> {
    let s = fs::read_to_string(path).map_err(|e| format!("{}: {}", path.display(), e))?;
    let b = unhex(s.trim())?;
    if b.len() != len {
        return Err(format!("{}: expected {} bytes, got {}", path.display(), len, b.len()));
    }
    Ok(b)
}

fn generate_keypair(dir: &Path, prefix: &str) -> Result<(), String> {
    fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    let mut seed = [0u8; 32];
    fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut seed))
        .map_err(|e| format!("/dev/urandom: {}", e))?;
    let sk = SigningKey::from_bytes(&seed);
    let sk_path = dir.join(format!("{}.key", prefix));
    let pub_path = dir.join(format!("{}.pub", prefix));
    fs::write(&sk_path, hex(&sk.to_bytes()) + "\n").map_err(|e| e.to_string())?;
    fs::set_permissions(&sk_path, fs::Permissions::from_mode(0o600))
        .map_err(|e| e.to_string())?;
    fs::write(&pub_path, hex(sk.verifying_key().as_bytes()) + "\n")
        .map_err(|e| e.to_string())?;
    let _ = fs::set_permissions(&pub_path, fs::Permissions::from_mode(0o444));
    Ok(())
}

fn require_release(gate: bool) -> Result<(), String> {
    if !gate {
        return Ok(());
    }
    // B4: release signing must never happen on an installed machine. This is a
    // speed bump, not a boundary (root is out of scope), but it makes the
    // provenance key impossible to use by accident from /usr/bin.
    if std::env::var("NLAZE_RELEASE").as_deref() != Ok("1") {
        return Err("release tooling: set NLAZE_RELEASE=1 (never run this on an installed machine)".into());
    }
    Ok(())
}

fn cmd_gen_keys(state: &Path, upstream: bool) -> Result<(), String> {
    require_release(upstream)?;
    generate_keypair(state, "machine")?;
    if upstream {
        generate_keypair(state, "upstream")?;
    }
    println!("keys in {}", state.display());
    Ok(())
}

fn cmd_sign_release(harness_root: &Path, weights: &Path, key: &Path, out: &Path,
                    upstream_pub: &Path) -> Result<(), String> {
    require_release(true)?;
    let harness = hash_harness(harness_root)?;
    let w = blake3_file(weights)?;
    let artifacts = artifacts_value(&harness, &w);
    let seed = read_key(key, 32)?;
    let sk = SigningKey::from_bytes(&seed[..32].try_into().unwrap());
    let sig: Signature = sk.sign(canonical(&artifacts).as_bytes());
    if let Some(parent) = out.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    fs::write(out, hex(&sig.to_bytes()) + "\n").map_err(|e| e.to_string())?;
    fs::write(upstream_pub, hex(sk.verifying_key().as_bytes()) + "\n")
        .map_err(|e| e.to_string())?;
    println!("release signature -> {}", out.display());
    Ok(())
}

fn cmd_update(harness_root: &Path, weights: &Path, state: &Path,
              upstream_pub: &Path, release_sig: &Path) -> Result<(), String> {
    fs::create_dir_all(state).map_err(|e| e.to_string())?;
    let machine_key = state.join("machine.key");
    if !machine_key.exists() {
        generate_keypair(state, "machine")?;
    }

    // Weights hashed ONCE at update (not at boot).
    let w = blake3_file(weights)?;
    let harness = hash_harness(harness_root)?;
    let artifacts = artifacts_value(&harness, &w);

    // Provenance: verify the shipped upstream signature over the artifacts.
    let pub_bytes = read_key(upstream_pub, 32)?;
    let vk = VerifyingKey::from_bytes(&pub_bytes[..32].try_into().unwrap())
        .map_err(|e| format!("upstream.pub: {}", e))?;
    let sig_bytes = read_key(release_sig, 64)?;
    let sig = Signature::from_slice(&sig_bytes).map_err(|e| e.to_string())?;
    vk.verify(canonical(&artifacts).as_bytes(), &sig)
        .map_err(|_| "UPSTREAM SIGNATURE INVALID — weights/harness not from this release".to_string())?;

    let manifest_path = state.join("manifest.json");
    let generation = if manifest_path.exists() {
        let old: Value = serde_json::from_str(
            &fs::read_to_string(&manifest_path).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
        old.get("generation").and_then(|g| g.as_u64()).unwrap_or(0) + 1
    } else {
        1
    };

    let mut manifest = json!({
        "version": 1,
        "generation": generation,
        "artifacts": artifacts,
        "upstream_sig": hex(&sig.to_bytes()),
    });
    let machine_seed = read_key(&machine_key, 32)?;
    let msk = SigningKey::from_bytes(&machine_seed[..32].try_into().unwrap());
    let msig: Signature = msk.sign(canonical(&manifest).as_bytes());
    manifest["machine_sig"] = json!(hex(&msig.to_bytes()));
    manifest["machine_pub"] = json!(hex(msk.verifying_key().as_bytes()));

    let tmp = state.join("manifest.json.tmp");
    fs::write(&tmp, serde_json::to_string_pretty(&manifest).unwrap() + "\n")
        .map_err(|e| e.to_string())?;
    fs::set_permissions(&tmp, fs::Permissions::from_mode(0o444))
        .map_err(|e| e.to_string())?;
    fs::rename(&tmp, &manifest_path).map_err(|e| e.to_string())?;
    println!("manifest generation {} -> {}", generation, manifest_path.display());
    Ok(())
}

fn cmd_verify(harness_root: &Path, state: &Path, upstream_pub: &Path) -> Value {
    let fail = |which: &str, detail: &str| -> Value {
        json!({ "ok": false, "failed": which, "detail": detail })
    };
    let manifest_path = state.join("manifest.json");
    let manifest: Value = match fs::read_to_string(&manifest_path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
    {
        Some(v) => v,
        None => return fail("manifest", "missing or unreadable manifest.json"),
    };

    // 1. UPSTREAM key — provenance over the artifact digests.
    let artifacts = match manifest.get("artifacts") {
        Some(a) => a.clone(),
        None => return fail("manifest", "no artifacts block"),
    };
    let upstream_sig_hex = manifest
        .get("upstream_sig")
        .and_then(|s| s.as_str())
        .unwrap_or("");
    let pub_bytes = match read_key(upstream_pub, 32) {
        Ok(b) => b,
        Err(e) => return fail("upstream", &e),
    };
    let vk = match VerifyingKey::from_bytes(&pub_bytes[..32].try_into().unwrap()) {
        Ok(v) => v,
        Err(e) => return fail("upstream", &e.to_string()),
    };
    let sig_bytes = match unhex(upstream_sig_hex) {
        Ok(b) if b.len() == 64 => b,
        _ => return fail("upstream", "missing/invalid upstream signature"),
    };
    let sig = match Signature::from_slice(&sig_bytes) {
        Ok(s) => s,
        Err(e) => return fail("upstream", &e.to_string()),
    };
    if vk.verify(canonical(&artifacts).as_bytes(), &sig).is_err() {
        return fail("upstream", "upstream signature does not match artifacts");
    }

    // 2. MACHINE key — local integrity over the whole manifest.
    let mut unsigned = manifest.clone();
    if let Some(obj) = unsigned.as_object_mut() {
        obj.remove("machine_sig");
        obj.remove("machine_pub");
    }
    let machine_sig_hex = manifest
        .get("machine_sig")
        .and_then(|s| s.as_str())
        .unwrap_or("");
    let machine_pub_hex = manifest
        .get("machine_pub")
        .and_then(|s| s.as_str())
        .unwrap_or("");
    let mp = match unhex(machine_pub_hex) {
        Ok(b) if b.len() == 32 => b,
        _ => return fail("machine", "missing/invalid machine public key"),
    };
    let mvk = match VerifyingKey::from_bytes(&mp[..32].try_into().unwrap()) {
        Ok(v) => v,
        Err(e) => return fail("machine", &e.to_string()),
    };
    let ms = match unhex(machine_sig_hex).ok().and_then(|b| Signature::from_slice(&b).ok()) {
        Some(s) => s,
        None => return fail("machine", "missing/invalid machine signature"),
    };
    if mvk.verify(canonical(&unsigned).as_bytes(), &ms).is_err() {
        return fail("machine", "machine signature does not match manifest");
    }

    // 3. Harness code — strict, re-hashed at EVERY boot. Weights are NOT
    //    re-hashed (hashed once at update).
    let expected: BTreeMap<String, String> = match serde_json::from_value(
        artifacts.get("harness").cloned().unwrap_or(Value::Null),
    ) {
        Ok(m) => m,
        Err(e) => return fail("harness", &e.to_string()),
    };
    let actual = match hash_harness(harness_root) {
        Ok(m) => m,
        Err(e) => return fail("harness", &e),
    };
    if actual != expected {
        let changed = expected
            .keys()
            .filter(|k| actual.get(*k) != expected.get(*k))
            .chain(actual.keys().filter(|k| !expected.contains_key(*k)))
            .cloned()
            .collect::<Vec<_>>()
            .join(", ");
        return fail("harness", &format!("harness files changed: {}", changed));
    }

    json!({
        "ok": true,
        "generation": manifest.get("generation").and_then(|g| g.as_u64()).unwrap_or(0),
        "harness_files": actual.len(),
    })
}

fn usage() -> String {
    "nlaze-manifest <gen-keys|sign-release|update|verify> [options]\n\
     env: NLAZE_HARNESS_ROOT NLAZE_STATE_DIR NLAZE_WEIGHTS NLAZE_UPSTREAM_PUB NLAZE_RELEASE_SIG"
        .into()
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let cmd = args.first().map(|s| s.as_str()).unwrap_or("");
    let mut opts: BTreeMap<String, String> = BTreeMap::new();
    let mut i = 1;
    while i + 1 < args.len() {
        if args[i].starts_with("--") {
            opts.insert(args[i].trim_start_matches('-').replace('-', "_"), args[i + 1].clone());
            i += 2;
        } else {
            i += 1;
        }
    }
    let get = |k: &str, env: &str, def: &str| -> String {
        opts.get(k).cloned().unwrap_or_else(|| {
            std::env::var(env).unwrap_or_else(|_| def.into())
        })
    };
    let harness_root = PathBuf::from(get("harness_root", "NLAZE_HARNESS_ROOT", "/usr/lib/nlaze/nlaze"));
    let state = PathBuf::from(get("state_dir", "NLAZE_STATE_DIR", "/var/lib/nlaze"));
    let weights = PathBuf::from(get("weights", "NLAZE_WEIGHTS", "/usr/lib/nlaze/models/model.safetensors"));
    let upstream_pub = PathBuf::from(get("upstream_pub", "NLAZE_UPSTREAM_PUB", "/usr/lib/nlaze/upstream.pub"));
    let release_sig = PathBuf::from(get("release_sig", "NLAZE_RELEASE_SIG", "/usr/lib/nlaze/release.sig"));

    let result: Result<Value, String> = match cmd {
        "gen-keys" => cmd_gen_keys(&PathBuf::from(opts.get("dir").cloned().unwrap_or_else(|| {
            std::env::var("NLAZE_STATE_DIR").unwrap_or_else(|_| "/var/lib/nlaze".into())
        })), opts.contains_key("upstream")).map(|_| json!({"ok": true})),
        "sign-release" => cmd_sign_release(
            &harness_root, &weights,
            &PathBuf::from(opts.get("key").cloned().unwrap_or_default()),
            &PathBuf::from(opts.get("out").cloned().unwrap_or_else(|| "/usr/lib/nlaze/release.sig".into())),
            &upstream_pub,
        ).map(|_| json!({"ok": true})),
        "update" => cmd_update(&harness_root, &weights, &state, &upstream_pub, &release_sig)
            .map(|_| json!({"ok": true})),
        "verify" => Ok(cmd_verify(&harness_root, &state, &upstream_pub)),
        _ => Err(usage()),
    };
    match result {
        Ok(v) => {
            println!("{}", canonical(&v));
            if v.get("ok").and_then(|o| o.as_bool()) == Some(false) {
                std::process::exit(1);
            }
        }
        Err(e) => {
            println!("{}", canonical(&json!({"ok": false, "failed": "error", "detail": e})));
            std::process::exit(1);
        }
    }
}
