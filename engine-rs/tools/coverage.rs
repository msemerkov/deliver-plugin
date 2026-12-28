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
        if name.is_empty() || !used.insert(name) || passed.get(name) != Some(&1) {
            return Err(format!(
                "missing, reused or ambiguous passing test {name:?} for {case:?}"
            ));
        }
        if complete {
            counts.get_mut(case.split('\t').next().unwrap()).unwrap().0 += 1;
        }
    }
    Ok(counts)
}

fn main() -> Result<(), String> {
    let mut log = String::new();
    io::stdin()
        .read_to_string(&mut log)
        .map_err(|e| e.to_string())?;
    let baseline = include_str!("../tests/contracts/baseline.tsv");
    let mappings = concat!(
        include_str!("../tests/contracts/alerts.tsv"),
        include_str!("../tests/contracts/budget.tsv"),
        include_str!("../tests/contracts/ci.tsv"),
        include_str!("../tests/contracts/cli.tsv"),
        include_str!("../tests/contracts/events.tsv"),
        include_str!("../tests/contracts/intake.tsv"),
        include_str!("../tests/contracts/maintenance.tsv"),
        include_str!("../tests/contracts/migration.tsv"),
        include_str!("../tests/contracts/next.tsv"),
        include_str!("../tests/contracts/proof.tsv"),
        include_str!("../tests/contracts/read.tsv"),
        include_str!("../tests/contracts/recovery.tsv"),
        include_str!("../tests/contracts/reviews.tsv"),
        include_str!("../tests/contracts/routes.tsv"),
    );
    let partial = include_str!("../tests/contracts/partial.tsv");
    let counts = check(baseline, mappings, partial, &log)?;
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
    if total != 526 || verified < 283 || verified + partial < 302 {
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
