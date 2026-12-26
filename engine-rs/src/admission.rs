//! One-shot admission without a workflow. Only the trusted launcher supplies
//! Claude's event stream. No decisions or commands are read from the export.
use crate::{canonical, gate, profile, review, runner, storage, workspace, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    fs::{self, File},
    io::Read,
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::Path,
    process::Command,
    time::Duration,
};

const REPORT: &str = ".agents/deliver/reports/assigned.json";
const MESSAGE: &str = "report_path: .agents/deliver/reports/assigned.json";
const LIMIT: u64 = 1024 * 1024;
const ROLES: [&str; 3] = [
    "deliver-code-reviewer",
    "deliver-correctness-reviewer",
    "deliver-spec-reviewer",
];

fn assigned(path: &Path) -> Result<Vec<u8>> {
    let f = workspace::regular_pinned(path).map_err(|_| "unavailable report")?;
    if f.metadata().map_err(|_| "unsafe report")?.nlink() != 1 {
        return Err("unsafe report".into());
    }
    let mut raw = Vec::new();
    f.take(LIMIT + 1)
        .read_to_end(&mut raw)
        .map_err(|_| "unavailable report")?;
    if raw.len() as u64 > LIMIT {
        return Err("oversize report".into());
    }
    Ok(raw)
}

fn parse(raw: &[u8]) -> Result<Value> {
    std::str::from_utf8(raw)
        .ok()
        .and_then(profile::strict)
        .ok_or_else(|| "invalid JSON".into())
}

fn observation() -> Result<(Value, bool, bool)> {
    let mut input = Vec::new();
    std::io::stdin()
        .read_to_end(&mut input)
        .map_err(|_| "invalid event")?;
    let e = parse(&input)?;
    let active = e["stop_hook_active"].as_bool().ok_or("invalid flag")?;
    if e["hook_event_name"] != "SubagentStop"
        || e["cwd"] != json!(env::current_dir().map_err(|_| "invalid cwd")?)
        || !ROLES
            .iter()
            .any(|role| e["agent_type"] == format!("deliver:{role}"))
        || ["agent_id", "session_id"]
            .iter()
            .any(|k| e[*k].as_str().is_none_or(str::is_empty))
    {
        return Err("invalid event".into());
    }
    let mut meta = json!({"session":e["session_id"],"role":e["agent_type"],"agent":e["agent_id"],
        "active":active,"message":e["last_assistant_message"],"digest":null});
    // Validate and hash the same bytes. The controller reads the assignment
    // independently after all writers have exited.
    if e["last_assistant_message"] == MESSAGE {
        if let Ok(raw) = assigned(Path::new(REPORT)) {
            if parse(&raw).is_ok_and(|doc| review::valid(&doc)) {
                meta["digest"] = json!(gate::hash(raw));
                return Ok((meta, active, true));
            }
        }
    }
    meta["feedback"] = json!(format!(
        "Correct the assigned JSON report and return exactly {MESSAGE}"
    ));
    Ok((meta, active, false))
}

pub fn observe() -> i32 {
    if let Ok((meta, active, valid)) = observation() {
        eprintln!("{meta}");
        if valid {
            return 0;
        }
        if !active {
            return 2;
        }
    }
    crate::review_stop::reject("Deliver: review admission refused.")
}

type Files = BTreeMap<String, Vec<u8>>;
fn snapshot(source: &Path) -> Result<Files> {
    let mut dirs = vec![source.to_owned()];
    let mut files = Files::new();
    while let Some(dir) = dirs.pop() {
        workspace::pinned(&dir).map_err(|_| "unsafe export")?;
        for entry in dir.read_dir().map_err(|_| "unreadable export")? {
            let item = entry.map_err(|_| "unreadable export")?;
            let ty = item.file_type().map_err(|_| "unreadable export")?;
            let path = item.path();
            if ty.is_dir() {
                dirs.push(path);
            } else if ty.is_file() {
                let name = path
                    .strip_prefix(source)
                    .ok()
                    .and_then(Path::to_str)
                    .ok_or("invalid export path")?;
                files.insert(
                    name.to_owned(),
                    workspace::read_pinned(&path).map_err(|_| "unreadable export")?,
                );
            } else {
                return Err("unsupported source entry".into());
            }
        }
    }
    if files.is_empty() {
        return Err("empty snapshot".into());
    }
    Ok(files)
}

fn verify(stream: &[u8], task: &Value) -> Result<String> {
    let text = std::str::from_utf8(stream).map_err(|_| "invalid stream")?;
    let mut events = vec![];
    let mut finished = false;
    for line in text.lines() {
        let row = profile::strict(line).ok_or("invalid stream")?;
        if row["session_id"] != task["session"] {
            return Err("foreign or incomplete session".into());
        }
        // Claude can emit successful results for both the parent and
        // background work. Every result must succeed and the last row must be one.
        finished = row["type"] == "result";
        if finished {
            if row["is_error"] != false || row["subtype"] != "success" {
                return Err("incomplete CLI".into());
            }
        } else if row["type"] == "system"
            && (row["hook_event"] == "SubagentStop"
                || matches!(
                    row["subtype"].as_str(),
                    Some("task_started" | "task_notification")
                ))
        {
            events.push(row);
        }
    }
    if !finished {
        return Err("incomplete CLI".into());
    }
    if !matches!(events.len(), 4 | 6) {
        return Err("hook sequence".into());
    }
    let start = &events[0];
    let end = &events[events.len() - 1];
    let agent = &start["task_id"];
    if start["subtype"] != "task_started"
        || start["subagent_type"] != task["role"]
        || agent.as_str().is_none_or(str::is_empty)
        || end["subtype"] != "task_notification"
        || end["task_id"] != *agent
        || end["status"] != "completed"
        || end["summary"] != MESSAGE
    {
        return Err("assignment mismatch".into());
    }
    let mut ids = BTreeSet::new();
    for (i, pair) in events[1..events.len() - 1].chunks_exact(2).enumerate() {
        let key = pair[0]["hook_id"]
            .as_str()
            .filter(|v| !v.is_empty())
            .ok_or("hook identity")?;
        let r = &pair[1];
        if pair[0]["subtype"] != "hook_started"
            || r["subtype"] != "hook_response"
            || !ids.insert(key)
            || r["hook_id"] != key
        {
            return Err("hook identity".into());
        }
        let last = events.len() == 4 || i == 1;
        let (code, outcome) = if last { (0, "success") } else { (2, "error") };
        if r["exit_code"] != code || r["outcome"] != outcome || r["stdout"] != "" {
            return Err("hook refused".into());
        }
        let meta = r["stderr"]
            .as_str()
            .and_then(profile::strict)
            .ok_or("hook binding")?;
        if meta["session"] != task["session"]
            || meta["agent"] != *agent
            || meta["role"] != task["role"]
            || meta["active"] != (i == 1)
        {
            return Err("hook binding".into());
        }
        if last {
            if meta["message"] != MESSAGE {
                return Err("unexpected report path".into());
            }
            return meta["digest"]
                .as_str()
                .map(str::to_owned)
                .ok_or_else(|| "missing digest".into());
        }
    }
    Err("hook sequence".into())
}

fn command(program: &str, dir: &Path) -> Command {
    let mut cmd = Command::new(program);
    cmd.current_dir(dir)
        .env_clear()
        .env("PATH", "/usr/bin:/bin");
    cmd
}

fn collect(
    root: &Path,
    files: &Files,
    fields: Value,
    launcher: &str,
    claude: Option<&crate::admission_claude::Claude>,
) -> Result<Value> {
    let reviewer = fields["reviewer"].as_str().ok_or("bad plan")?;
    let dir = root.join(reviewer);
    let repo = dir.join("repo");
    let file = repo.join(REPORT);
    fs::create_dir(&dir).map_err(|_| "unsafe assignment")?;
    fs::create_dir_all(file.parent().unwrap()).map_err(|_| "unsafe assignment")?;
    for (name, bytes) in files {
        let path = repo.join("candidate").join(name);
        fs::create_dir_all(path.parent().unwrap())
            .and_then(|_| fs::write(path, bytes))
            .map_err(|_| "copy failed")?;
    }
    let id = storage::uuid4()?;
    let session = format!(
        "{}-{}-{}-{}-{}",
        &id[..8],
        &id[8..12],
        &id[12..16],
        &id[16..20],
        &id[20..]
    );
    let task = json!({"role":format!("deliver:{reviewer}"),"fields":fields,"session":session,
        "message":MESSAGE,"repo":repo,"file":file,"root":dir});
    let plan = dir.join("assignment.json");
    storage::atomic(&plan, &task)?;
    let cmd = if let Some(client) = claude {
        client.command(&dir, &task)?
    } else {
        let mut cmd = command(launcher, &dir);
        cmd.arg(plan);
        cmd
    };
    let (output, _) =
        runner::separate(cmd, Duration::from_secs(60)).map_err(|_| "launch failed")?;
    if output.code != Some(0) {
        return Err("launch failed".into());
    }
    if claude.is_some() {
        crate::admission_claude::record(&dir, &output.data)?;
    }
    let digest = verify(&output.data, &task)?;
    if snapshot(&repo.join("candidate"))? != *files {
        return Err("changed candidate".into());
    }
    let raw = assigned(&file)?;
    if gate::hash(&raw) != digest {
        return Err("report replaced".into());
    }
    let report = parse(&raw)?;
    if fields
        .as_object()
        .unwrap()
        .iter()
        .any(|(k, v)| report[k] != *v)
    {
        return Err("stale report".into());
    }
    if !review::valid(&report) {
        return Err("schema".into());
    }
    fs::write(root.join(format!("{reviewer}.json")), raw).map_err(|_| "freeze failed")?;
    Ok(report)
}

pub fn run(args: &[String]) -> Result<Value> {
    execute(args, None)
}

pub fn execute(args: &[String], claude: Option<crate::admission_claude::Claude>) -> Result<Value> {
    let [job, export, cycle, roles, launcher, sep, consumer, argv @ ..] = args else {
        return Err("bad plan".into());
    };
    let cycle = cycle.parse::<u8>().map_err(|_| "bad plan")?;
    let roles: Vec<_> = roles.split(',').collect();
    if !(1..=3).contains(&cycle)
        || sep != "--"
        || roles.iter().any(|role| !ROLES.contains(role))
        || roles.iter().collect::<BTreeSet<_>>().len() != roles.len()
        || [launcher, consumer]
            .iter()
            .any(|p| !Path::new(p).is_absolute())
    {
        return Err("bad plan".into());
    }
    let source = Path::new(export);
    if source.is_symlink() {
        return Err("unsafe export".into());
    }
    let source = source.canonicalize().map_err(|_| "unsafe export")?;
    let job = Path::new(job);
    let parent = job
        .parent()
        .filter(|v| !v.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
        .canonicalize()
        .map_err(|_| "bad plan")?;
    let root = parent.join(job.file_name().ok_or("bad plan")?);
    if root.starts_with(&source) {
        return Err("overlapping export".into());
    }
    // An exclusive directory is the claim. Even an interrupted job is spent.
    fs::DirBuilder::new()
        .mode(0o700)
        .create(&root)
        .map_err(|_| "spent or unavailable job")?;
    File::open(parent)
        .and_then(|dir| dir.sync_all())
        .map_err(|_| "claim failed")?;
    let id = storage::uuid4()?;
    storage::atomic(
        &root.join("spent"),
        &json!({"job_id":id,"cycle":cycle,"roles":roles}),
    )?;
    let files = snapshot(&source)?;
    if claude.is_some()
        && files
            .get("brief.md")
            .is_none_or(|b| b.iter().all(u8::is_ascii_whitespace))
    {
        return Err("missing review brief".into());
    }
    let encoded: Value = files
        .iter()
        .map(|(name, data)| (name.clone(), json!(STANDARD.encode(data))))
        .collect();
    let digest = gate::hash(canonical::document(&encoded, true));
    let mut reports = json!({});
    for role in roles {
        let fields = json!({"reviewer":role,"job_id":id,"snapshot_sha256":digest,"cycle":cycle});
        reports[role] = collect(&root, &files, fields, launcher, claude.as_ref())?;
    }
    // A valid negative verdict still belongs to the review cycle. Freeze all
    // requested reports, but never deliver a rejected bundle to the consumer.
    if reports
        .as_object()
        .unwrap()
        .values()
        .any(|r| r["verdict"] != "NO_OBJECTIONS")
    {
        return Err("objections".into());
    }
    let bundle = root.join("bundle.json");
    storage::atomic(
        &bundle,
        &json!({"files":encoded,"snapshot_sha256":digest,"reports":reports}),
    )?;
    let input = workspace::regular(&bundle).map_err(|_| "bundle unavailable")?;
    if snapshot(&source)? != files {
        return Err("changed snapshot".into());
    }
    let mut cmd = command(consumer, &root);
    cmd.args(argv);
    if runner::consume(cmd, input)
        .map_err(|_| "consumer failed")?
        .code
        != Some(0)
    {
        return Err("consumer failed".into());
    }
    Ok(json!({"accepted":true,"job_id":id,"snapshot_sha256":digest,"cycle":cycle}))
}
