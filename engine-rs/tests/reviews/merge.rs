use super::*;

const CMD: &str = "merge-review-reports";
const OUT: &str = "new folder/merged.json";
const CODE: &str = "deliver-code-reviewer";
const A: &str = "./вход 0.json";
const B: &str = "./вход 1.json";
const C: &str = "./вход 2.json";

fn finding(source: &str) -> Value {
    json!({"id":source,"source":source,"summary":"Не учтён часовой пояс","owner":"tester","rule":"Correctness","fix":"сохранить зону","location":"./src/main.py:40","severity":"MINOR"})
}

fn input(issues: &[Value]) -> Value {
    json!({"verdict":"NO_OBJECTIONS","issues":issues})
}

fn merged(reviewers: &[&str], issues: &[Value]) -> Value {
    json!({"verdict":"NO_OBJECTIONS","reviewer":"deliver-merged-review","issues":issues,"merged_from":reviewers,"positive_notes":[]})
}

fn sources(mut item: Value, names: &[&str]) -> Value {
    item["sources"] = json!(names);
    item["source"] = json!(names.join("+"));
    item
}

fn prepare(root: &Sandbox, docs: &[Value]) {
    for (doc, path) in docs.iter().zip([A, B, C]) {
        fs::write(root.0.join(path), doc.to_string()).unwrap();
    }
}

fn compare(docs: &[Value], expected: Value) -> Value {
    let root = Sandbox::new();
    prepare(&root, docs);
    let args = &[OUT, A, B, C][..=docs.len()];
    let out = root.run(CMD, args, 0);
    assert!(out.stdout.is_empty() && out.stderr.is_empty());
    for (name, doc) in args[1..].iter().zip(docs) {
        assert_eq!(
            fs::read(root.0.join(name)).unwrap(),
            doc.to_string().as_bytes()
        );
    }
    let raw = fs::read(root.0.join(OUT)).unwrap();
    let actual = report(&raw);
    assert_eq!(actual, expected, "{docs:?}");
    root.run("validate-review-json", &[OUT], 0);
    actual
}

#[test]
fn metadata() {
    let mut first = clean();
    first["reviewer"] = json!("");
    first["positive_notes"] = json!(["", "OK", "OK"]);
    let mut second = clean();
    second["reviewer"] = json!("A");
    let mut last = second.clone();
    last["diff_base"] = json!("origin/main");
    last["positive_notes"] = json!(["OK", "отлично"]);
    let mut expected = merged(&[A, "A"], &[]);
    expected["positive_notes"] = json!(["OK", "отлично"]);
    expected["diff_base"] = json!("origin/main");
    compare(&[first, second, last], expected);
    compare(&[clean()], merged(&[A], &[]));
    let mut empty = clean();
    empty["diff_base"] = json!("");
    let mut expected = merged(&[A], &[]);
    expected["diff_base"] = json!("");
    compare(&[empty], expected);
}

#[test]
fn priority_and_source_order() {
    let mut low = finding(CODE);
    low["confidence"] = json!("CONFIRMED");
    let mut high = finding(CORRECT);
    high["confidence"] = json!("CONFIRMED");
    high["severity"] = json!("BLOCKER");
    high["fix"] = json!("");
    high["summary"] = json!("не учтён часовой пояс клиента.");
    high["location"] = json!("/checkout/src/main.py:43:2");
    high["extra"] = json!({"field":42});
    let mut lo = input(&[low.clone()]);
    lo["reviewer"] = json!(CODE);
    let hi = json!({"issues":[high],"verdict":"OBJECTIONS","reviewer":CORRECT});
    for (a, b, order) in [(&lo, &hi, [CODE, CORRECT]), (&hi, &lo, [CORRECT, CODE])] {
        let mut winner = sources(high.clone(), &order);
        winner["fix"] = low["fix"].clone();
        let mut expected = merged(&order, &[winner]);
        expected["verdict"] = json!("OBJECTIONS");
        compare(&[a.clone(), b.clone()], expected);
    }
}

#[test]
fn confidence_tie_and_empty_sources() {
    let mut a = finding("a");
    let mut b = finding("b");
    let mut c = finding("c");
    a["confidence"] = json!("PLAUSIBLE");
    b["confidence"] = json!("CONFIRMED");
    c["confidence"] = json!("CONFIRMED");
    c["sources"] = json!([]);
    compare(
        &[input(&[a, b.clone(), c])],
        merged(&[A], &[sources(b, &["a", "b", "c"])]),
    );
}

#[test]
fn remerge() {
    let original = compare(
        &[input(&[finding("a")]), input(&[finding("b")])],
        merged(&[A, B], &[sources(finding("a"), &["a", "b"])]),
    );
    let mut bc = finding("b+c");
    bc["sources"] = json!(["b", "c", "a"]);
    compare(
        &[original.clone(), input(&[bc, finding("c")]), original],
        merged(
            &["deliver-merged-review", B],
            &[sources(finding("a"), &["a", "b", "c"])],
        ),
    );
}

#[test]
fn distinct() {
    for (key, value) in [
        ("owner", "implementer"),
        ("location", "src/main.py:44"),
        ("location", "main.py:40"),
        ("location", "/other/not-src/main.py:40"),
        ("summary", "Повторная запись при сбое"),
        ("summary", "Учтён часовой пояс"),
        ("summary", "Не учтён часовой пояс 2"),
        ("summary", "Не учтён часовой пояс для клиента"),
        ("summary", "Не учтён часовой пояс!"),
    ] {
        let mut b = finding("b");
        b[key] = json!(value);
        b["fix"] = json!("other");
        compare(
            &[input(&[finding(CODE)]), input(&[b.clone()])],
            merged(
                &[A, B],
                &[sources(finding(CODE), &[CODE]), sources(b, &["b"])],
            ),
        );
    }
}

fn pair(key: &str, fields: &[(&str, &str, bool)]) {
    for &(left, right, combine) in fields {
        let mut a = finding(CODE);
        let mut b = finding("b");
        a[key] = json!(left);
        b[key] = json!(right);
        let docs = [input(&[a.clone(), b.clone()])];
        let issues = if combine {
            vec![sources(a, &[CODE, "b"])]
        } else {
            vec![sources(a, &[CODE]), sources(b, &["b"])]
        };
        compare(&docs, merged(&[A], &issues));
    }
}
#[test]
fn tokens() {
    pair(
        "summary",
        &[
            ("x <= y", "x < y", false),
            ("x != y", "x == y", false),
            ("...", "...", false),
            ("No retry", "no retry allowed", false),
            (
                "Straße lacks test coverage",
                "STRASSE lacks test coverage...",
                true,
            ),
            (
                "Не учтён часовой пояс",
                "не учтён часовой пояс клиента",
                true,
            ),
        ],
    );
}
#[test]
fn locations() {
    pair(
        "location",
        &[
            ("", "", false),
            ("src", "src", true),
            ("src", "src:1", false),
            ("/a/src:1", "/b/src:1", false),
            ("././src:10-18:3", "src:13", true),
            ("src:90:1", "src:94:1", false),
            ("src:١٠", "src:12", true),
            ("src:18446744073709551616", "src:18446744073709551617", true),
        ],
    );
}
#[test]
fn first_matching_group() {
    let rows = ["1", "7", "4"].map(|id| {
        let mut item = finding(id);
        item["location"] = json!(format!("a:{id}"));
        item
    });
    compare(
        &[input(&rows)],
        merged(
            &[A],
            &[
                sources(rows[0].clone(), &["1", "4"]),
                sources(rows[1].clone(), &["7"]),
            ],
        ),
    );
}

#[test]
fn errors() {
    let root = Sandbox::new();
    let mut main = clean();
    main["diff_base"] = json!("main");
    let mut other = clean();
    other["diff_base"] = json!("other");
    prepare(&root, &[clean(), main, other]);
    let usage =
        "Usage: deliver-engine merge-review-reports <output.json> <in1.json> [<in2.json> ...]\n";
    let dest = root.0.join(OUT);
    let dir = dest.parent().unwrap();
    for (args, message) in [
        (&[][..], usage),
        (&[OUT], usage),
        (
            &[OUT, A, B, C],
            "Conflicting diff_base: ./вход 1.json ('main') and ./вход 2.json ('other')\n",
        ),
        (
            &[OUT, A, "missing.json"],
            "Missing review report file: missing.json.\n",
        ),
    ] {
        let out = root.run(CMD, args, 1);
        assert_eq!(out.stderr, message.as_bytes());
        assert!(!dir.exists());
    }
    fs::create_dir(dir).unwrap();
    for bad in [
        None,
        Some("{}"),
        Some("{"),
        Some(r#"{"issues":[false],"issues":[],"verdict":"NO_OBJECTIONS"}"#),
    ] {
        fs::write(&dest, "sentinel").unwrap();
        if let Some(raw) = bad {
            fs::write(root.0.join(C), raw).unwrap();
        }
        root.run(CMD, &[OUT, A, B, C], 1);
        assert_eq!(fs::read(&dest).unwrap(), b"sentinel");
        assert_eq!(fs::read_dir(dir).unwrap().count(), 1);
    }
}

#[test]
fn bare_output_and_in_place() {
    let root = Sandbox::new();
    prepare(&root, &[input(&[finding(CODE)])]);
    root.run(CMD, &["merged.json", A], 0);
    root.run(CMD, &["merged.json", "merged.json", A], 0);
    let doc = report(&fs::read(root.0.join("merged.json")).unwrap());
    assert_eq!(
        doc,
        merged(
            &["deliver-merged-review", A],
            &[sources(finding(CODE), &[CODE])]
        )
    );
}

#[test]
fn symlinks() {
    let root = Sandbox::new();
    prepare(&root, &[clean()]);
    let dest = root.0.join(OUT);
    let dir = dest.parent().unwrap();
    fs::create_dir(dir).unwrap();
    symlink(root.0.join(A), &dest).unwrap();
    let original = fs::read(root.0.join(A)).unwrap();
    root.run(CMD, &[OUT, A], 1);
    assert!(dest.is_symlink());
    assert_eq!(fs::read(root.0.join(A)).unwrap(), original);
    root.run(CMD, &["dest.json", OUT], 1);
    assert!(!root.0.join("dest.json").exists());
    symlink(dir, root.0.join("alias")).unwrap();
    root.run(CMD, &["alias/new.json", A], 1);
    assert!(!dir.join("new.json").exists());
}
