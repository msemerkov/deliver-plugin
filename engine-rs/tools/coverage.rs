//! Check the migration manifest against successful native libtest output.
use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, Read};

type Counts<'a> = BTreeMap<&'a str, (usize, usize)>;

fn check<'a>(
    baseline: &'a str,
    mappings: &str,
    partial: &str,
    log: &str,
) -> Result<Counts<'a>, String> {
    let mut cases = BTreeSet::new();
    let mut counts = Counts::new();
    let mut lines = baseline.lines();
    if lines.next() != Some("suite\tclass\tmethod") {
        return Err("invalid baseline header".into());
    }
    for line in lines {
        let fields: Vec<_> = line.split('\t').collect();
        if fields.len() != 3 || fields.iter().any(|s| s.trim().is_empty()) || !cases.insert(line) {
            return Err(format!("invalid or duplicate baseline case {line:?}"));
        }
        counts.entry(fields[0]).or_default().1 += 1;
    }
    let mut passed = BTreeMap::new();
    for line in log.lines() {
        if let Some(name) = line
            .strip_prefix("test ")
            .and_then(|s| s.strip_suffix(" ... ok"))
        {
            *passed.entry(name).or_insert(0) += 1;
        }
    }
    let mut used = BTreeSet::new();
    for (line, complete) in mappings
        .lines()
        .map(|line| (line, true))
        .chain(partial.lines().map(|line| (line, false)))
    {
        let (case, name) = line
            .rsplit_once('\t')
            .ok_or_else(|| format!("bad mapping {line:?}"))?;
        if !cases.remove(case) {
            return Err(format!("unknown or duplicate baseline case {case:?}"));
        }
        for name in name.split(',') {
            if name.is_empty() || !used.insert(name) || passed.get(name) != Some(&1) {
                return Err(format!(
                    "missing, reused or ambiguous passing test {name:?} for {case:?}"
                ));
            }
        }
        if complete {
            counts.get_mut(case.split('\t').next().unwrap()).unwrap().0 += 1;
        }
    }
    Ok(counts)
}

const SCHEMA: &str = include_str!("../tests/contracts/schema.tsv");

fn schema_proof(log: &str) -> Result<(), String> {
    let mut count = 0;
    for row in SCHEMA.lines() {
        let name = row.rsplit_once('\t').ok_or("invalid schema mapping")?.1;
        let verdicts: &[&str] = if name == "local::test_named_test_only_red" {
            &["valid"]
        } else {
            &["valid", "invalid"]
        };
        for verdict in verdicts {
            let proof = format!("schema-verified {name} {verdict}");
            if log.lines().filter(|l| *l == proof).count() != 1 {
                return Err(format!("missing or duplicate schema check {proof:?}"));
            }
            count += 1;
        }
    }
    if count != 7 {
        return Err("unexpected schema coverage".into());
    }
    Ok(())
}

fn main() -> Result<(), String> {
    let mut log = String::new();
    io::stdin()
        .read_to_string(&mut log)
        .map_err(|e| e.to_string())?;
    let baseline = include_str!("../tests/contracts/baseline.tsv");
    let mappings = concat!(
        include_str!("../tests/contracts/admission.tsv"),
        include_str!("../tests/contracts/alerts.tsv"),
        include_str!("../tests/contracts/budget.tsv"),
        include_str!("../tests/contracts/chat.tsv"),
        include_str!("../tests/contracts/checks.tsv"),
        include_str!("../tests/contracts/ci.tsv"),
        include_str!("../tests/contracts/cli.tsv"),
        include_str!("../tests/contracts/client.tsv"),
        include_str!("../tests/contracts/context.tsv"),
        include_str!("../tests/contracts/events.tsv"),
        include_str!("../tests/contracts/hook.tsv"),
        include_str!("../tests/contracts/intake.tsv"),
        include_str!("../tests/contracts/maintenance.tsv"),
        include_str!("../tests/contracts/metrics.tsv"),
        include_str!("../tests/contracts/migration.tsv"),
        include_str!("../tests/contracts/next.tsv"),
        include_str!("../tests/contracts/operator.tsv"),
        include_str!("../tests/contracts/proof.tsv"),
        include_str!("../tests/contracts/publish.tsv"),
        include_str!("../tests/contracts/read.tsv"),
        include_str!("../tests/contracts/recovery.tsv"),
        include_str!("../tests/contracts/reviews.tsv"),
        include_str!("../tests/contracts/routes.tsv"),
    );
    let partial = include_str!("../tests/contracts/partial.tsv");
    let schema = match std::env::args().skip(1).collect::<Vec<_>>().as_slice() {
        [] => false,
        [arg] if arg == "--schema" => true,
        _ => return Err("usage: coverage [--schema]".into()),
    };
    let (mappings, partial) = if schema {
        schema_proof(&log)?;
        (format!("{mappings}{SCHEMA}"), partial.to_owned())
    } else {
        (mappings.to_owned(), format!("{partial}{SCHEMA}"))
    };
    let counts = check(baseline, &mappings, &partial, &log)?;
    let partial = partial.lines().count();
    let (mut verified, mut total) = (0, 0);
    for (suite, (done, n)) in counts {
        println!("{suite}\t{done}/{n}");
        verified += done;
        total += n;
    }
    println!(
        "Native contracts {verified}/{total}, pending {} (including {partial} partial)",
        total - verified
    );
    if total != 526 || verified < if schema { 484 } else { 480 } || verified + partial < 516 {
        return Err("unexpected baseline size or native coverage regression".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    const BASE: &str = "suite\tclass\tmethod\ns\tc\ta\ns\tc\tb\n";
    const MAP: &str = "s\tc\ta\tcli::a\n";
    const OK: &str = "test cli::a ... ok\n";
    #[test]
    fn requires_schema_proof() {
        let mut log = String::new();
        for row in SCHEMA.lines() {
            let name = row.rsplit_once('\t').unwrap().1;
            log.push_str(&format!("schema-verified {name} valid\n"));
            if !name.starts_with("local::") {
                log.push_str(&format!("schema-verified {name} invalid\n"));
            }
        }
        assert!(schema_proof(&log).is_ok());
        assert!(schema_proof("").is_err());
        assert!(schema_proof(&log.repeat(2)).is_err());
        assert!(schema_proof(&log.replacen(" invalid", " valid", 1)).is_err());
    }
    #[test]
    fn counts_partial_migration() {
        assert_eq!(check(BASE, MAP, "", OK).unwrap()["s"], (1, 2));
    }
    #[test]
    fn requires_partial_tests_without_counting_them() {
        assert_eq!(check(BASE, "", MAP, OK).unwrap()["s"], (0, 2));
        assert!(check(BASE, MAP, MAP, OK).is_err());
        assert!(check(BASE, "", MAP, "").is_err());
    }
    #[test]
    fn requires_all_parts_of_split_case() {
        let map = "s\tc\ta\tcli::a,cli::b";
        let both = format!("{OK}test cli::b ... ok\n");
        assert_eq!(check(BASE, map, "", &both).unwrap()["s"], (1, 2));
        assert!(check(BASE, map, "", OK).is_err());
        assert!(check(BASE, &format!("{map},"), "", &both).is_err());
        assert!(check(BASE, &format!("{map},cli::a"), "", &both).is_err());
    }
    #[test]
    fn requires_unique_success() {
        for log in [
            "",
            "test cli::a ... ignored",
            "test cli::a ... FAILED",
            &OK.repeat(2),
        ] {
            assert!(check(BASE, MAP, "", log).is_err());
        }
    }
    #[test]
    fn rejects_invalid_crosswalk() {
        for map in [
            "s\tc\tx\tcli::a",
            "bad",
            &MAP.repeat(2),
            &format!("{MAP}s\tc\tb\tcli::a"),
        ] {
            assert!(check(BASE, map, "", OK).is_err());
        }
        assert!(check(&format!("{BASE}s\tc\ta"), MAP, "", OK).is_err());
    }
}
