use super::*;
use std::collections::BTreeMap;

fn hex(s: &Value, len: usize) -> bool {
    s.as_str().is_some_and(|s| {
        s.len() == len
            && s.bytes()
                .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
    })
}
pub fn metadata(m: &Value, platform: &str) {
    assert!(PLATFORMS.contains(&platform));
    assert_eq!(m["format"], 1);
    assert_eq!(m["platform"], platform);
    assert_eq!(m["baseline"], BASE);
    assert!(hex(&m["candidate"], 40));
    assert_ne!(m["candidate"], BASE);
    assert!(hex(&m["bench"], 64));
    let bins = m["binaries"].as_array().unwrap();
    assert!(bins.len() == 2 && bins[0] != bins[1] && bins.iter().all(|h| hex(h, 64)));
    for k in ["git", "kernel", "rustc"] {
        assert!(!m[k].as_str().unwrap().is_empty());
    }
}

// Twice the median, then nearest-rank p95. Compare before rounding to ms.
#[derive(Clone, Copy, Debug)]
pub struct Stat([[u128; 2]; 3]);
impl Stat {
    pub fn noisy(&self) -> bool {
        let [base, _, control] = self.0;
        base.into_iter()
            .zip(control)
            .any(|(b, c)| b.abs_diff(c) * 20 >= b)
    }
    fn verdict(&self) -> &'static str {
        if self.noisy() {
            "шум"
        } else if self.0[1][1] * 20 > self.0[0][1] * 21 {
            "регрессия"
        } else {
            "OK"
        }
    }
}
fn ns(v: &Value) -> u64 {
    v.as_u64().filter(|n| *n > 0).expect("positive nanoseconds")
}
pub fn stats(rows: &[Value], gate: bool, pairs: usize) -> Vec<Stat> {
    assert!(pairs >= 2 && pairs % 2 == 0);
    assert_eq!(rows.len(), 3 * pairs);
    for (n, triple) in rows.chunks_exact(3).enumerate() {
        let mut order = ORDER;
        if n % 2 == 1 {
            order.reverse();
        }
        for (r, variant) in triple.iter().zip(order) {
            assert_eq!(r["pair"], n);
            assert_eq!(r["variant"], variant);
            assert!(hex(&r["reply"], 64));
            assert_eq!(r["reply"], triple[0]["reply"]);
            let elapsed = ns(&r["ns"]);
            if gate {
                let parts = r["parts"].as_array().unwrap();
                assert_eq!(parts.len(), STEPS.len());
                assert_eq!(
                    elapsed as u128,
                    parts.iter().map(|x| ns(x) as u128).sum::<u128>()
                );
            } else {
                assert!(r.get("parts").is_none());
            }
        }
    }
    (0..=if gate { STEPS.len() } else { 0 })
        .map(|index| {
            Stat(ORDER.map(|v| {
                let mut sorted: Vec<_> = rows
                    .iter()
                    .filter(|r| r["variant"] == v)
                    .map(|r| {
                        ns(if index == 0 {
                            &r["ns"]
                        } else {
                            &r["parts"][index - 1]
                        }) as u128
                    })
                    .collect();
                sorted.sort_unstable();
                [
                    sorted[pairs / 2 - 1] + sorted[pairs / 2],
                    sorted[(pairs * 95).div_ceil(100) - 1],
                ]
            }))
        })
        .collect()
}

fn matrix() -> BTreeMap<String, Vec<Vec<Stat>>> {
    let mut m = BTreeMap::new();
    for (op, size, edit) in [
        ("gate_b", 12, true),
        ("resume", 12, false),
        ("next", 12, false),
        ("state", 12, false),
        ("state", 100000, false),
    ] {
        m.insert(key(op, size, edit), vec![]);
    }
    for op in ["inspect", "cached"] {
        for size in SIZES {
            for edit in [false, true] {
                m.insert(key(op, size, edit), vec![]);
            }
        }
    }
    m
}
fn repeat(trials: &[Vec<Stat>]) -> bool {
    trials.len() == 1 && trials[0].iter().any(Stat::noisy)
}
pub fn print(dir: &Path, expected: Option<&str>) -> bool {
    let mut complete = true;
    let mut commit = expected.map(Value::from);
    for platform in PLATFORMS {
        let mut m = matrix();
        println!("## {platform}\n");
        let p = dir.join(format!("{platform}.jsonl"));
        if p.try_exists().unwrap() {
            let text = fs::read_to_string(p).unwrap();
            let mut docs = text.lines().map(|s| {
                let doc = serde_json::from_str::<Value>(s).unwrap();
                assert_eq!(doc.to_string(), s, "raw data must be canonical JSON");
                doc
            });
            let meta = docs.next().unwrap();
            metadata(&meta, platform);
            assert_eq!(
                *commit.get_or_insert_with(|| meta["candidate"].clone()),
                meta["candidate"],
                "unexpected candidate SHA for {platform}"
            );
            println!(
                "Кандидат {}. База {BASE}.\n",
                meta["candidate"].as_str().unwrap()
            );
            for doc in docs {
                let name = doc["condition"].as_str().unwrap();
                let trials = m.get_mut(name).expect("unknown condition");
                assert!(trials.is_empty() || repeat(trials), "unexpected repeat");
                assert_eq!(doc["trial"], trials.len() + 1);
                trials.push(stats(
                    doc["rows"].as_array().unwrap(),
                    name.starts_with("gate_b/"),
                    PAIRS,
                ));
            }
        }
        println!("| Условие | Серия | Пар | База мс | Кандидат мс | Контроль мс | Δ p95 | Оценка |\n|---|---:|---:|---:|---:|---:|---:|---|");
        for (name, trials) in m {
            for (i, trial) in trials.iter().enumerate() {
                for (s, label) in trial.iter().zip(std::iter::once("всего").chain(STEPS)) {
                    let [base, cand, ctrl] = s.0.map(|[twice, p95]| {
                        format!("{:.3}/{:.3}", twice as f64 / 2e6, p95 as f64 / 1e6)
                    });
                    let delta = 100. * (s.0[1][1] as f64 / s.0[0][1] as f64 - 1.);
                    println!("| {name} {label} | {} | {PAIRS} | {base} | {cand} | {ctrl} | {delta:+.2}% | {} |",i+1,s.verdict());
                    if i + 1 == trials.len() && s.verdict() == "регрессия" {
                        complete = false;
                    }
                }
            }
            if trials.is_empty() || repeat(&trials) {
                println!(
                    "| {name} | {} | 0 | — | — | — | — | не проведено |",
                    trials.len() + 1
                );
                complete = false;
            }
        }
        println!();
    }
    complete
}

#[cfg(test)]
mod tests {
    use super::*;
    fn rows() -> Vec<Value> {
        (0..PAIRS)
            .flat_map(|i| {
                let mut labels = ORDER;
                if i % 2 == 1 {
                    labels.reverse();
                }
                labels.map(|v| json!({"variant":v,"pair":i,"ns":i+1,"reply":sha(i.to_string())}))
            })
            .collect()
    }
    #[test]
    fn exact_statistics_and_thresholds() {
        assert_eq!(stats(&rows(), false, PAIRS)[0].0, [[21, 19]; 3]);
        assert_eq!(Stat([[200, 100], [300, 105], [208, 104]]).verdict(), "OK");
        assert_eq!(
            Stat([[200, 100], [300, 106], [208, 104]]).verdict(),
            "регрессия"
        );
        assert!(Stat([[200, 100], [300, 106], [210, 101]]).noisy());
        assert!(Stat([[200, 100], [300, 106], [200, 95]]).noisy());
    }
    #[test]
    fn phase_noise_requires_one_repeat_even_if_total_is_stable() {
        let mut r = rows();
        for row in &mut r {
            row["ns"] = json!(500);
            row["parts"] = if row["variant"] == "control" {
                json!([105, 95, 100, 100, 100])
            } else {
                json!([100, 100, 100, 100, 100])
            };
        }
        let s = stats(&r, true, PAIRS);
        assert!(!s[0].noisy());
        assert!(repeat(std::slice::from_ref(&s)));
        assert!(!repeat(&[s.clone(), s]));
        r[0]["ns"] = json!(1);
        assert!(std::panic::catch_unwind(|| stats(&r, true, PAIRS)).is_err());
    }
    #[test]
    fn reject_missing_pairs_unbalanced_order_invalid_cost_and_outcome_drift() {
        let r = rows();
        assert!(std::panic::catch_unwind(|| stats(&r[..57], false, PAIRS)).is_err());
        for (k, v) in [
            ("variant", json!("base")),
            ("pair", json!(0)),
            ("ns", json!(0)),
            ("ns", json!(-1)),
            ("reply", json!(sha("different"))),
        ] {
            let mut bad = r.clone();
            bad[3][k] = v;
            assert!(std::panic::catch_unwind(|| stats(&bad, false, PAIRS)).is_err());
        }
    }
    #[test]
    fn empty_directory_leaves_all_conditions_unmeasured() {
        assert_eq!(matrix().len(), 17);
        let s = sandbox::Sandbox::new();
        assert!(!print(&s.root, None));
    }

    #[test]
    fn aggregate_requires_same_candidate_and_records_all_platforms() {
        let s = sandbox::Sandbox::new();
        let populate = |platform: &str, commit: &str| {
            let meta = json!({"platform":platform,"format":1,"baseline":BASE,"candidate":commit,
                "bench":sha("bench"),"binaries":[sha("base"),sha("candidate")],
                "rustc":"1.87","git":"2.50","kernel":"example"});
            let mut f = fs::File::create(s.root.join(format!("{platform}.jsonl"))).unwrap();
            writeln!(f, "{meta}").unwrap();
            for name in matrix().into_keys() {
                let mut samples = rows();
                if name.starts_with("gate_b/") {
                    for row in &mut samples {
                        row["ns"] = json!(500);
                        row["parts"] = json!([100, 100, 100, 100, 100]);
                    }
                }
                writeln!(f, "{}", json!({"condition":name,"trial":1,"rows":samples})).unwrap();
            }
        };
        let commit = "b".repeat(40);
        for platform in PLATFORMS {
            populate(platform, &commit);
        }
        assert!(print(&s.root, None));
        assert!(print(&s.root, Some(&commit)));
        // All three series agree with one another but belong to another run.
        let other = "c".repeat(40);
        assert!(std::panic::catch_unwind(|| print(&s.root, Some(&other))).is_err());
        assert!(std::panic::catch_unwind(|| print(&s.root, Some(&commit[..7]))).is_err());
        populate(PLATFORMS[2], &other);
        assert!(std::panic::catch_unwind(|| print(&s.root, None)).is_err());
    }
}
