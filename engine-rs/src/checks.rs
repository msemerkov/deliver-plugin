//! RED, full GREEN and replay of the current tests on the original implementation.
use crate::{
    canonical::digest,
    config, gate, guidance, matrix, regression, runner,
    state::{field, sha},
    storage, transition, workspace, Result,
};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    fs::{self, DirBuilder, OpenOptions},
    io::Write,
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

fn attempt(s: &Value) -> Result<PathBuf> {
    let flow = field(s, "flow_id")?;
    if flow.is_empty()
        || !flow
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
    {
        return Err("invalid_flow_id".into());
    }
    let dir =
        workspace::safe_relative(&format!(".agents/deliver/checks/{flow}/{}", s["revision"]))?;
    DirBuilder::new()
        .mode(0o700)
        .recursive(true)
        .create(&dir)
        .map_err(|_| "attempt_unavailable")?;
    let mut number = 0u64;
    for entry in dir.read_dir().map_err(|_| "attempt_unavailable")? {
        let name = entry.map_err(|_| "attempt_unavailable")?.file_name();
        let name = name.to_string_lossy();
        if name.bytes().all(|b| b.is_ascii_digit()) {
            number = number.max(name.parse().map_err(|_| "invalid_attempt")?)
        }
    }
    let folder = dir.join(number.checked_add(1).ok_or("invalid_attempt")?.to_string());
    DirBuilder::new()
        .mode(0o700)
        .create(&folder)
        .map_err(|_| "attempt_unavailable")?;
    Ok(folder)
}
fn write(path: &Path, data: &[u8]) -> Result<()> {
    let path = workspace::safe_relative(path.to_str().ok_or("unsafe_path")?)?;
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)
        .and_then(|mut f| f.write_all(data))
        .map_err(|_| "check_log_unavailable".into())
}
fn extend(out: &mut Value, source: &Value) {
    out.as_object_mut()
        .unwrap()
        .extend(source.as_object().unwrap().clone());
}
pub fn apply(
    s: &mut Value,
    now: &Value,
    e: &mut Value,
    kind: &str,
    note: &mut Option<Value>,
) -> Result<()> {
    let folder = attempt(s)?;
    let result = (|| {
        let mut checks = Checks::new(s, now, &folder)?;
        checks.commands(s, e, kind == "red")?;
        let after = workspace::inspect(s)?;
        if now != &after
            || workspace::evidence(s, &after)?
                .as_object()
                .unwrap()
                .iter()
                .any(|(k, v)| e[k] != *v)
        {
            return Err("changed_during_action".to_string());
        }
        transition::apply(s, kind, kind, e)
    })();
    if let Err(ref err) = result {
        write(
            &folder.join("rejected.json"),
            json!({"step":kind,"reason":err.split(':').next()})
                .to_string()
                .as_bytes(),
        )?;
        *note = guidance::attempt(s);
    }
    result
}

fn under(cfg: &Value, name: &str) -> bool {
    cfg["tests"].as_array().is_some_and(|roots| {
        roots
            .iter()
            .filter_map(Value::as_str)
            .any(|p| Path::new(name).starts_with(p))
    })
}
fn files(cfg: &Value, now: &Value) -> Result<Value> {
    let mut files = now["files"].as_object().ok_or("invalid_snapshot")?.clone();
    files.retain(|name, _| under(cfg, name));
    Ok(Value::Object(files))
}
struct Base(PathBuf);
impl Drop for Base {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn base(cfg: &Value, tests: &Value, head: &Value) -> Result<(Base, Value)> {
    if !sha(head, true) {
        return Err("invalid_binding".into());
    }
    let root = std::env::temp_dir()
        .canonicalize()
        .map_err(|_| "temp_unavailable")?
        .join(format!("deliver-{:032x}", storage::nonce()?));
    DirBuilder::new()
        .mode(0o700)
        .create(&root)
        .map_err(|_| "temp_unavailable")?;
    let tmp = Base(root);
    let root = &tmp.0;
    workspace::git(
        Path::new("."),
        &[
            "clone",
            "--quiet",
            "--no-hardlinks",
            "--no-checkout",
            ".",
            root.to_str().ok_or("unsafe_path")?,
        ],
    )?;
    workspace::git(
        root,
        &["checkout", "--quiet", "--detach", head.as_str().unwrap()],
    )?;
    for name in workspace::git(root, &["ls-files", "-z"])?.split_terminator('\0') {
        if under(cfg, name) && tests.get(name).is_none() {
            fs::remove_file(root.join(name)).map_err(|_| "unsafe_regression_path")?
        }
    }
    for (name, value) in tests.as_object().unwrap() {
        if value.as_str().is_none_or(|v| v.starts_with("link:")) {
            return Err("unsafe_regression_path".into());
        }
        let source = workspace::safe_relative(name)?;
        let mut path = root.clone();
        for component in source.components() {
            path.push(component);
            if path.is_symlink() {
                return Err("unsafe_regression_path".into());
            }
        }
        fs::create_dir_all(path.parent().unwrap())
            .and_then(|_| fs::copy(source, path))
            .map_err(|_| "unsafe_regression_path")?;
    }
    let now = workspace::initial(root, None)?;
    if files(cfg, &now)? != *tests {
        return Err("regression_copy_mismatch".into());
    }
    Ok((tmp, now["files"].clone()))
}
struct Checks<'a> {
    cfg: &'a Value,
    folder: &'a Path,
    plan: Vec<Value>,
    tests: Value,
    previous: BTreeSet<String>,
    timeout: Duration,
    mapping: Option<Value>,
    trace: Option<Value>,
}
impl<'a> Checks<'a> {
    fn new(s: &'a Value, now: &Value, folder: &'a Path) -> Result<Self> {
        let cfg = &s["config"];
        let plan = gate::checks(s)?;
        config::validate(cfg)?;
        let timeout = Duration::from_secs(
            cfg.get("timeout")
                .map_or(Some(900), Value::as_u64)
                .filter(|n| *n > 0)
                .ok_or("invalid_timeout")?,
        );
        Ok(Self {
            cfg,
            folder,
            plan,
            tests: files(cfg, now)?,
            previous: BTreeSet::new(),
            timeout,
            mapping: None,
            trace: None,
        })
    }
    fn discover(&mut self, proof: &Value) {
        if let Some(ids) = proof["discovered"].as_array() {
            self.previous
                .extend(ids.iter().filter_map(Value::as_str).map(str::to_string))
        }
    }
    fn commands(&mut self, s: &Value, e: &mut Value, red: bool) -> Result<()> {
        let cwd = std::env::current_dir().map_err(|_| "workspace_unavailable")?;
        let mut results = json!({});
        let mut binding = None;
        if !red {
            self.mapping = matrix::load(s)?
        }
        if red || s["spec_order"] == "tests-first" {
            config::regression(self.cfg, &self.plan, true)?;
            let test = self
                .plan
                .iter()
                .find(|i| i["id"] == "test")
                .ok_or("invalid_command:test")?
                .clone();
            let spec = &self.cfg["regression"];
            let path = spec["path"]
                .as_str()
                .or_else(|| test["argv"].as_array()?.last()?.as_str())
                .ok_or("invalid_regression")?;
            let hash = self.tests[path]
                .as_str()
                .filter(|v| !v.starts_with("link:"))
                .and_then(|v| v.split_once(':'))
                .map_or("", |(_, h)| h);
            let b = json!({"test_path":path,"test_id":spec["id"].as_str().unwrap_or(path),"test_hash":digest(&self.tests),"test_sha256":hash});
            let journal = s["journal"].as_array().unwrap();
            let first = journal.iter().find(|r| r["type"] == "red");
            let prior = &s["red_evidence"];
            if spec["targeted"] == true {
                self.discover(prior);
                for row in journal
                    .iter()
                    .filter(|r| r["type"] == "red" || r["type"] == "green")
                {
                    for k in ["test", "recheck"] {
                        self.discover(&row["evidence"]["checks"][k])
                    }
                }
            }
            if red && first.is_none() {
                let mut proof = b.clone();
                proof["base_head"] = s["before"]["head"].clone();
                results["test"] = self.run("test", &test, &cwd, Some(&proof), true)?;
            } else if red
                || !gate::artifacts(prior)
                || b.as_object().unwrap().iter().any(|(k, v)| prior[k] != *v)
            {
                let head = first
                    .and_then(|r| r["evidence"]["checks"]["test"].get("base_head"))
                    .unwrap_or(&s["diff_base"]);
                let (tmp, snapshot) = base(self.cfg, &self.tests, head)?;
                let mut proof = b.clone();
                proof["base_head"] = head.clone();
                proof["snapshot"] = json!(digest(&snapshot));
                let key = if red { "test" } else { "recheck" };
                results[key] = self.run(key, &test, &tmp.0, Some(&proof), true)?;
                self.discover(&results[key]);
                if workspace::initial(&tmp.0, None)?["files"] != snapshot {
                    return Err("changed_during_action".into());
                }
            }
            if red {
                e["expected_failure"] = json!(true);
                e["checks"] = results;
                return Ok(());
            }
            binding = Some(b);
        }
        for item in self.plan.clone() {
            if !results.as_object().unwrap().is_empty() {
                let current = workspace::inspect(s)?;
                if current != s["before"]
                    || workspace::evidence(s, &current)?
                        .as_object()
                        .unwrap()
                        .iter()
                        .any(|(k, v)| k != "base" && s[k] != *v)
                {
                    return Err("changed_during_action".into());
                }
            }
            let key = field(&item, "id")?;
            let proof = if key == "test" {
                binding.as_ref()
            } else {
                None
            };
            results[key] = self.run(key, &item, &cwd, proof, false)?;
            if item["required"] == true && results[key]["exit"] != 0 {
                e["passed"] = json!(false);
                e["owner"] = json!(if key == "coverage" {
                    "tester"
                } else {
                    "implementer"
                });
                e["checks"] = results;
                return Ok(());
            }
        }
        e["passed"] = json!(true);
        e["checks"] = results;
        if let Some(trace) = self.trace.take() {
            if s.get("claim").is_some() {
                e["mapping_hash"] = json!(digest(self.mapping.as_ref().ok_or("missing_matrix")?));
            }
            e["matrix"] = trace
        }
        Ok(())
    }
    fn run(
        &mut self,
        key: &str,
        item: &Value,
        cwd: &Path,
        binding: Option<&Value>,
        red: bool,
    ) -> Result<Value> {
        let required = item["required"] == true;
        let mut meta = json!({"required":required});
        let report = self.folder.join(format!("{key}.report"));
        let argv: Vec<_> = item["argv"]
            .as_array()
            .unwrap()
            .iter()
            .map(|a| a.as_str().unwrap())
            .collect();
        let mut cmd = Command::new(argv[0]);
        cmd.current_dir(cwd);
        let script = binding.is_some() && self.cfg.get("regression").is_none();
        let targeted = binding.is_some() && self.cfg["regression"]["targeted"] == true;
        let phase = if red { "red" } else { "green" };
        if let Some(b) = binding {
            extend(&mut meta, b);
            if targeted {
                cmd.env("DELIVER_TEST_PHASE", phase)
                    .env("DELIVER_TEST_ID", field(b, "test_id")?)
                    .env("DELIVER_TEST_PATH", field(b, "test_path")?);
            }
        }
        #[cfg(not(feature = "legacy-compat"))]
        cmd.args(&argv[1..]);
        #[cfg(feature = "legacy-compat")]
        if script && self.tests.get(*argv.last().unwrap()).is_some() {
            cmd.args(&argv[1..argv.len() - 1]).args([
                "-c",
                include_str!("script_runner.py"),
                argv.last().unwrap(),
            ]);
        } else {
            cmd.args(&argv[1..]);
        }
        let mapped = key == "test" && !red && self.mapping.is_some();
        let collect = binding.is_some() || mapped;
        if collect {
            workspace::safe_relative(report.to_str().unwrap())?;
            if report.symlink_metadata().is_ok() {
                return Err("report_already_exists".into());
            }
            cmd.env(
                "DELIVER_TEST_REPORT",
                std::env::current_dir()
                    .map_err(|_| "workspace_unavailable")?
                    .join(&report),
            );
        }
        let grant = crate::ready::write_lock()?;
        let (code, output, mut reason) = match runner::run_check(cmd, self.timeout, grant) {
            Ok(out) => (
                out.code,
                out.data,
                match out.code {
                    None => "command_timeout",
                    Some(0) => "passed",
                    Some(77) => "skipped",
                    _ => "command_failed",
                },
            ),
            Err(_) => (None, Vec::new(), "command_start_failed"),
        };
        let mut data = vec![];
        if code.is_some() && collect {
            if let Some(path) = workspace::safe(report.to_str().unwrap()) {
                if let Ok(bytes) = workspace::read_regular(&path) {
                    data = bytes;
                    meta["report"] = json!(report);
                    meta["report_sha256"] = json!(gate::hash(&data));
                }
            }
        }
        if let (Some(exit), Some(b)) = (code, binding) {
            let spec = &self.cfg["regression"];
            let parsed = regression::parse(spec["format"].as_str().unwrap_or(""), &data);
            let mut complete = true;
            if targeted {
                meta["phase"] = json!(phase);
                meta["discovered"] = parsed
                    .as_ref()
                    .map_or_else(|| json!([]), |r| r.inventory(b, red, &self.previous));
                complete = meta["discovered"] != json!([]);
            }
            let verified = || {
                complete
                    && b["test_sha256"] != ""
                    && if script {
                        #[cfg(feature = "legacy-compat")]
                        {
                            self.script(&argv, cwd, &data, red)
                        }
                        #[cfg(not(feature = "legacy-compat"))]
                        {
                            false
                        }
                    } else {
                        parsed.is_some_and(|r| r.verified(self.cfg, cwd, red))
                    }
            };
            if red {
                reason = if exit == 1 && verified() {
                    "expected_failure"
                } else {
                    "expected_failure_missing"
                };
            } else if exit == 0 && !verified() {
                reason = "target_not_passed"
            }
        }
        let log = self.folder.join(format!("{key}.log"));
        write(&log, &output)?;
        extend(
            &mut meta,
            &json!({"log":log,"exit":code,"sha256":gate::hash(&output),"reason":reason}),
        );
        write(&log.with_extension("json"), meta.to_string().as_bytes())?;
        if (required && code.is_none())
            || matches!(reason, "expected_failure_missing" | "target_not_passed")
        {
            return Err(format!("{reason}:{}", log.display()));
        }
        if mapped && reason == "passed" {
            self.trace = Some(matrix::evaluate(
                self.mapping.as_ref().unwrap(),
                &data,
                &meta,
                &self.tests,
            ))
        }
        Ok(meta)
    }

    // Only the explicit legacy Python-script profile needs Python's AST.
    #[cfg(feature = "legacy-compat")]
    fn script(&self, argv: &[&str], cwd: &Path, data: &[u8], red: bool) -> bool {
        let Ok(Value::Array(pair)) = serde_json::from_slice(data) else {
            return false;
        };
        if pair.len() != 2 {
            return false;
        }
        let mut cmd = Command::new(argv[0]);
        cmd.current_dir(cwd).args(["-I","-B","-S","-c",r#"import ast,sys
tree=ast.parse(open(sys.argv[1],"rb").read())
nodes=[n for n in ast.walk(tree) if isinstance(n,ast.Assert)]
if len(nodes)==1 and nodes[0] is tree.body[-1] and (len(tree.body)==1 or tree.body[-2].end_lineno!=nodes[0].lineno):
    print(nodes[0].lineno)
"#,argv.last().unwrap()]);
        let Ok(out) = runner::run(cmd, self.timeout) else {
            return false;
        };
        if out.code != Some(0) {
            return false;
        }
        let Ok(line) = String::from_utf8_lossy(&out.data).trim().parse::<u64>() else {
            return false;
        };
        if red {
            pair[0] == "failed"
                && pair[1][0] == line
                && pair[1][1].as_str().is_some_and(|msg| {
                    self.cfg["expected_failure"]
                        .as_str()
                        .is_some_and(|m| msg.contains(m))
                })
        } else {
            pair[0] == "passed"
        }
    }
}
