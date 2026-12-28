//! Experimental v2 reader. Deliberately no mutation or publication dispatch.
mod canonical;
mod state;
mod view;
mod workspace;

use serde_json::{json, Value};
use std::env;
use std::path::Path;

type Result<T> = std::result::Result<T, String>;

fn run(args: &[String]) -> Result<Value> {
    let args: Vec<_> = args.iter().map(String::as_str).collect();
    let (shadow, args) = match args.as_slice() {
        ["--shadow", rest @ ..] => (true, rest),
        rest => (false, rest),
    };
    match args {
        ["snapshot"] if !shadow => workspace::snapshot(None),
        ["snapshot", "--inspect"] => workspace::snapshot(Some(&state::load(shadow)?)),
        ["validate-state"] => {
            let s = state::load(shadow)?;
            Ok(json!({"version":2, "mode":s["mode"],"flow_id":s["flow_id"],
                      "revision":s["revision"],"step":s["step"]}))
        }
        ["next"] => view::next(&state::load(shadow)?, Path::new("")),
        ["next", "--plugin-root", root] if Path::new(root).is_absolute() => {
            view::next(&state::load(shadow)?, Path::new(root))
        }
        _ => Err("unsupported_command".into()),
    }
}

fn main() {
    let args: std::result::Result<Vec<_>, _> =
        env::args_os().skip(1).map(|a| a.into_string()).collect();
    match args
        .map_err(|_| "invalid_argument".into())
        .and_then(|a| run(&a))
    {
        Ok(v) => println!("{v}"),
        Err(reason) => {
            eprintln!("{}", json!({"accepted":false,"reason":reason}));
            std::process::exit(1)
        }
    }
}
