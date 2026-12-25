//! The real `turul` program against a pretend server.

use std::time::{Duration, Instant};

use serde_json::{Value, json};
use turul_testkit::program::{Program, Ran, run};
use turul_testkit::turul::{Consent, FAILED, FINISHED, Outcome, WITHHELD};
use turul_testkit::{Answer, Repository, Turul, trials};

const TURUL: &str = env!("CARGO_BIN_EXE_turul");

fn main() {
    let mut all = trials!(
        true;
        without_a_terminal_it_prints_help_and_ends,
        there_is_no_command_for_the_terminal_interface,
        a_server_must_be_chosen_and_be_safe,
    );
    // Elsewhere the keyring belongs to the system and cannot be taken away.
    all.extend(trials!(
        cfg!(target_os = "linux");
        without_a_keyring_nobody_is_asked_to_sign_in,
    ));
    all.extend(trials!(
        Program::has_keyring(TURUL);
        signing_in_and_out,
        a_refused_sign_in_leaves_nothing_behind,
        a_server_with_tokens_reads_one_from_standard_input,
        every_command_asks_for_a_sign_in,
        an_expired_sign_in_is_renewed_and_an_ended_one_is_forgotten,
        many_programs_renew_one_sign_in_without_spending_a_token_twice,
        every_failure_has_its_exit_code,
        linking_everything_signs_in_once_for_each_page,
        typed_credentials_come_from_standard_input_only,
        a_failing_account_does_not_stop_the_others,
        a_review_is_waited_for_and_shown,
        reviews_that_go_wrong_have_their_own_exit_code,
        findings_decide_the_exit_code_only_when_asked,
        a_withheld_result_never_counts_as_clean,
        waiting_can_be_left_out_and_can_end_early,
        what_to_review_must_be_clear,
        everything_about_a_review_can_be_shown,
        everything_is_available_as_json,
        failures_are_json_when_asked,
        uncommitted_work_is_sent_along,
        without_uncommitted_work_nothing_is_sent,
    ));
    run(all);
}

/// Somebody who has signed in.
fn signed_in(turul: &Turul) -> Program {
    let program = Program::new(TURUL, turul.url());
    program.run(&["login"]).ends(0);
    program
}

fn calls(turul: &Turul, method: &str, path: &str) -> Vec<Value> {
    let asked = turul.stub.asked(path);
    let asked = asked.iter().filter(|request| request.method == method);
    asked
        .map(|request| {
            if request.body.is_empty() {
                Value::Null
            } else {
                request.json()
            }
        })
        .collect()
}

#[track_caller]
fn assert_has(text: &str, parts: &[&str]) {
    for part in parts {
        assert!(text.contains(part), "{part:?} is missing in\n{text}");
    }
}

// --- without a sign-in -----------------------------------------------------------------

fn without_a_terminal_it_prints_help_and_ends() {
    let ran = Program::new(TURUL, "").run(&[]).ends(0);
    assert_has(&ran.out, &["Usage: turul", "review", "Exit codes:"]);
}

fn there_is_no_command_for_the_terminal_interface() {
    let ran = Program::new(TURUL, "").run(&["tui"]).ends(2);
    assert_has(&ran.err, &["unrecognized subcommand"]);
}

fn a_server_must_be_chosen_and_be_safe() {
    let program = Program::new(TURUL, "");
    let ran = program.run(&["reviews"]).ends(2);
    assert_has(&ran.err, &["TURUL_SERVER", "--server"]);
    for wrong in [
        "http://turul.example",
        "ftp://127.0.0.1",
        "https://a:b@turul.example",
    ] {
        program.run(&["--server", wrong, "reviews"]).ends(2);
    }
    let missing = [
        "--server",
        "https://turul.example",
        "--ca-file",
        "nowhere.pem",
    ];
    let ran = program.run(&[&missing[..], &["status"]].concat());
    assert_has(&ran.err, &["nowhere.pem"]);
    assert_ne!(ran.code, 0);
}

fn without_a_keyring_nobody_is_asked_to_sign_in() {
    let turul = Turul::start();
    let mut program = Program::new(TURUL, turul.url());
    program.set("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nowhere");
    for command in [&["login"][..], &["whoami"], &["--json", "login"]] {
        let ran = program.run(command).ends(1);
        assert_has(&ran.err, &["the system keyring cannot be used"]);
        assert_eq!(ran.out, "");
    }
    assert!(turul.stub.requests().is_empty());
}

// --- signing in ------------------------------------------------------------------------

fn signing_in_and_out() {
    let turul = Turul::start();
    let program = Program::new(TURUL, turul.url());
    let ran = program.run(&["login"]).ends(0);
    assert_has(
        &ran.err,
        &[
            "/login/approve",
            "WDJB-MJHT",
            "5 minutes",
            "4 accounts not linked",
        ],
    );
    assert_has(&ran.out, &["as alice"]);

    let ran = program.run(&["whoami"]).ends(0);
    assert_has(
        &ran.out,
        &["alice on http://127.0.0.1", "backend, rules-only"],
    );
    let ran = program.run(&["status"]).ends(0);
    assert_has(&ran.out, &["is ready", "Signed in as alice"]);

    assert_has(&program.run(&["logout"]).ends(0).out, &["Signed out"]);
    assert_eq!(turul.stub.asked("/login/revoke").len(), 1);
    assert_has(&program.run(&["logout"]).ends(0).out, &["not signed in"]);
    assert_has(&program.run(&["status"]).ends(0).out, &["Not signed in"]);
    program.run(&["whoami"]).ends(3);
}

fn a_refused_sign_in_leaves_nothing_behind() {
    let turul = Turul::start();
    turul.world().consent = Consent::Refuse;
    let program = Program::new(TURUL, turul.url());
    assert_ne!(program.run(&["login"]).code, 0);
    program.run(&["whoami"]).ends(3);
}

fn a_server_with_tokens_reads_one_from_standard_input() {
    let turul = Turul::start();
    turul.world().by_token = true;
    turul.world().allow("handed-out");
    let program = Program::new(TURUL, turul.url());
    program.run_with(&["login"], "wrong\n").ends(3);
    program.run(&["whoami"]).ends(3);
    program.run(&["login"]).ends(2);
    let ran = program.run_with(&["login"], "handed-out\r\n").ends(0);
    assert!(!ran.out.contains("handed-out") && !ran.err.contains("handed-out"));
    program.run(&["whoami"]).ends(0);
}

fn every_command_asks_for_a_sign_in() {
    let turul = Turul::start();
    let program = Program::new(TURUL, turul.url());
    for command in [
        "whoami",
        "profiles",
        "accounts",
        "accounts link",
        "accounts unlink code",
        "accounts check code",
        "review 102 --profile backend",
        "reviews",
        "show",
        "cancel latest",
        "context",
        "diff",
        "graph",
        "evidence",
        "usage",
    ] {
        let words: Vec<_> = command.split(' ').collect();
        let ran = program.run(&words).ends(3);
        assert_has(&ran.err, &["turul login"]);
        assert_eq!(ran.out, "", "{command}");
    }
}

fn an_expired_sign_in_is_renewed_and_an_ended_one_is_forgotten() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    turul.world().end_sign_ins(false);
    program.run(&["whoami"]).ends(0);
    turul.world().end_sign_ins(true);
    program.run(&["whoami"]).ends(3);
    let asked = turul.stub.requests().len();
    program.run(&["whoami"]).ends(3);
    assert_eq!(
        turul.stub.requests().len(),
        asked,
        "there is nothing left to try"
    );
}

fn many_programs_renew_one_sign_in_without_spending_a_token_twice() {
    let turul = Turul::start();
    turul.world().lifetime = 1;
    let program = signed_in(&turul);
    turul.world().lifetime = 3600;
    let before = turul.stub.asked("/login/token").len();
    let running: Vec<_> = (0..5).map(|_| program.start(&["whoami"])).collect();
    for one in running {
        one.finish().ends(0);
    }
    assert_eq!(turul.stub.asked("/login/token").len(), before + 1);
}

fn every_failure_has_its_exit_code() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    for (status, name, code) in [
        (422, "invalid", 2),
        (403, "denied", 4),
        (403, "account_not_linked", 4),
        (403, "account_expired", 4),
        (403, "account_refused", 4),
        (404, "not_found", 1),
        (409, "conflict", 1),
        (410, "expired", 1),
        (500, "internal", 5),
        (503, "unavailable", 5),
    ] {
        let answer = Answer::error(status, name, "the reason \u{1b}[31m");
        turul.world().answer("GET /v1/reviews", answer);
        let ran = program.run(&["reviews"]).ends(code);
        assert_has(&ran.err, &["error: ", "the reason"]);
        let hint = match name {
            "account_not_linked" | "account_expired" => Some("run \"turul accounts link\""),
            "account_refused" => Some("run \"turul accounts link NAME\""),
            _ => None,
        };
        assert_eq!(ran.err.contains("turul accounts link"), hint.is_some());
        assert_has(&ran.err, hint.as_slice());
    }
    turul
        .world()
        .answer("GET /v1/reviews", Answer::text(200, "<html>"));
    program.run(&["reviews"]).ends(1);
    turul.stub.stop();
    program.run(&["reviews"]).ends(5);
    program.run(&["status"]).ends(5);
}

// --- accounts --------------------------------------------------------------------------

fn linking_everything_signs_in_once_for_each_page() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let ran = program.run(&["accounts"]).ends(0);
    assert_has(&ran.out, &["ACCOUNT", "code", "not linked", "cloud"]);

    let ran = program.run(&["accounts", "link"]).ends(2);
    assert_has(
        &ran.err,
        &[
            "To link code, work-items",
            "personal: needs a typed credential",
        ],
    );
    assert_has(&ran.out, &["code: linked", "work-items: linked"]);
    assert_eq!(turul.stub.asked("/provider/device").len(), 1);
    let sent = calls(&turul, "PUT", "/v1/accounts/code");
    assert_eq!(sent, calls(&turul, "PUT", "/v1/accounts/work-items"));
    assert!(sent[0]["refresh_token"].is_string());

    let ran = program.run(&["accounts", "link", "code", "--json"]).ends(0);
    assert_eq!(ran.json(), json!([{"account": "code", "ok": true}]));
    program.run(&["accounts", "check"]).ends(0);
    program.run(&["accounts", "unlink", "code"]).ends(0);
    program.run(&["accounts", "check", "code"]).ends(4);
    program.run(&["accounts", "unlink", "nobody"]).ends(1);
    program.run(&["accounts", "link", "nobody"]).ends(1);
}

fn typed_credentials_come_from_standard_input_only() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let link = ["accounts", "link", "personal"];
    let ran = program.run_with(&link, "typed-key\n").ends(0);
    assert!(!ran.err.contains("typed-key"));
    assert_eq!(
        calls(&turul, "PUT", "/v1/accounts/personal")[0]["token"],
        "typed-key"
    );
    program.run_with(&link, "").ends(2);
    program.run_with(&link, "\n").ends(2);
    program.run(&[&link[..], &["typed-key"]].concat()).ends(1);

    let end = [
        "accounts",
        "link",
        "code",
        "--kind",
        "bearer",
        "--expires-at",
        "2036-01-31T12:00:00Z",
    ];
    program.run_with(&end, "typed-key\n").ends(0);
    let sent = &calls(&turul, "PUT", "/v1/accounts/code")[0];
    assert_eq!(sent["expires_at"], "2036-01-31T12:00:00Z");
    program
        .run_with(&["accounts", "link", "code", "--kind", "aws"], "x\n")
        .ends(2);

    let link = ["accounts", "link", "cloud"];
    program
        .run_with(&link, "AKIA0000000000000001\nhidden\nsession\n")
        .ends(0);
    let exported = "{\n \"Version\": 1,\n \"AccessKeyId\": \"AKIA0000000000000001\",\n \"SecretAccessKey\": \
        \"hidden\",\n \"SessionToken\": \"session\",\n \"Expiration\": \"2036-01-31T12:00:00Z\"\n}\n";
    program.run_with(&link, exported).ends(0);
    let sent = calls(&turul, "PUT", "/v1/accounts/cloud");
    assert_eq!(sent[0]["access_key_id"], sent[1]["access_key_id"]);
    assert_eq!(sent[0]["session_token"], "session");
    assert_eq!(sent[1]["expires_at"], "2036-01-31T12:00:00Z");
    let ran = program
        .run_with(&link, "{\"AccessKeyId\": \"hidden\"}")
        .ends(2);
    assert!(!ran.err.contains("hidden"));
}

fn a_failing_account_does_not_stop_the_others() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    turul.world().answer(
        "PUT /v1/accounts/code",
        Answer::error(403, "provider_denied", "the provider refused"),
    );
    let ran = program
        .run(&["accounts", "link", "code", "work-items"])
        .ends(4);
    assert_has(&ran.out, &["work-items: linked"]);
    assert_has(
        &ran.err,
        &["code: the provider refused", "1 of 2 accounts failed"],
    );
}

// --- reviews ---------------------------------------------------------------------------

fn a_review_is_waited_for_and_shown() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let ran = program
        .run(&[
            "review",
            "102",
            "--profile",
            "backend",
            "--ticket",
            "SHOP-7",
            "--related",
            "storefront=main..next",
            "--submission-key",
            "one-review",
        ])
        .ends(0);
    assert_has(&ran.err, &["has been accepted", "running"]);
    assert_has(
        &ran.out,
        &[
            "Change 102",
            "2 findings",
            "1. CRITICAL The storefront calls a removed endpoint",
            "src/OrdersController.cs:3-4",
            "src/api.ts:12",
            "Signals",
            "not findings",
            "Gaps",
            "concurrency",
            "the build server did not answer",
            "Calls through reflection",
            "not reviewed for data: nothing in this change to examine",
            "1 claim refuted",
        ],
    );
    assert!(!ran.out.contains("A refuted claim"));
    let request = &turul.stub.asked("/v1/reviews")[0];
    assert_eq!(request.header("idempotency-key"), Some("one-review"));
    assert_eq!(
        request.json(),
        json!({
            "profile": "backend", "selection": {"change": 102}, "tickets": ["SHOP-7"],
            "related": {"storefront": {"base": "main", "head": "next"}},
        })
    );
    assert_has(
        &program.run(&["show", "--all"]).ends(0).out,
        &["A refuted claim"],
    );
}

fn reviews_that_go_wrong_have_their_own_exit_code() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    turul.world().outcome = Outcome::Failure;
    let ran = program.run(&["review", "102", "-p", "backend"]).ends(6);
    assert_has(&ran.out, &["failed: the source could not be read"]);
    program.run(&["show"]).ends(0);
    program.run(&["show", "--wait"]).ends(6);
    program.run(&["show", FAILED, "--fail-on", "low"]).ends(6);

    turul.world().outcome = Outcome::Endless;
    let id = program
        .run(&["review", "102", "-p", "backend", "--no-wait"])
        .ends(0)
        .out;
    let waiting = program.start(&["show", id.trim(), "--wait"]);
    std::thread::sleep(Duration::from_millis(300));
    program.run(&["cancel", &id[..8]]).ends(0);
    assert_has(&waiting.finish().ends(6).out, &["cancelled"]);
    program.run(&["cancel", id.trim()]).ends(1);
}

fn findings_decide_the_exit_code_only_when_asked() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let review = ["review", "102", "-p", "backend"];
    program.run(&review).ends(0);
    program
        .run(&[&review[..], &["--fail-on", "critical"]].concat())
        .ends(7);
    program.run(&["show", FINISHED, "--fail-on", "low"]).ends(7);
    turul.world().outcome = Outcome::Clean;
    let ran = program
        .run(&[&review[..], &["--fail-on", "low"]].concat())
        .ends(0);
    assert_has(&ran.out, &["no findings"]);
}

fn a_withheld_result_never_counts_as_clean() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let ran = program.run(&["show", WITHHELD, "--fail-on", "low"]).ends(4);
    assert_has(&ran.out, &["withheld"]);
    let ran = program.run(&["reviews"]).ends(0);
    let row = ran
        .out
        .lines()
        .find(|line| line.starts_with(&WITHHELD[..8]));
    assert_has(row.expect("the row is there"), &["withheld"]);
    assert!(!ran.out.contains("no findings"));
}

fn waiting_can_be_left_out_and_can_end_early() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    turul.world().outcome = Outcome::Endless;
    let ran = program.run(&["review", "102", "-p", "backend", "--no-wait", "--json"]);
    assert_eq!(ran.ends(0).json()["state"], "queued");
    let start = Instant::now();
    let ran = program
        .run(&["review", "102", "-p", "backend", "--timeout", "1s"])
        .ends(5);
    assert!(start.elapsed() < Duration::from_secs(20));
    assert_has(&ran.err, &["turul show"]);
}

fn what_to_review_must_be_clear() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    assert_has(
        &program.run(&["review", "-p", "backend"]).ends(2).err,
        &["--uncommitted"],
    );
    assert_has(
        &program.run(&["review", "102"]).ends(2).err,
        &["backend, rules-only"],
    );
    turul.world().profiles.truncate(1);
    program
        .run(&["review", "--base", "main", "--head", "next"])
        .ends(0);
    let sent = calls(&turul, "POST", "/v1/reviews");
    assert_eq!(
        sent[0]["selection"],
        json!({"base": "main", "head": "next"})
    );
    program
        .run(&["review", "102", "--related", "a=1", "--related", "a=2"])
        .ends(2);
    program.run(&["show", "ffffffff"]).ends(1);
}

fn everything_about_a_review_can_be_shown() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    for (command, parts) in [
        (
            "profiles",
            &["backend  Order service", "none, only the built-in rules"][..],
        ),
        (
            "context 6f1c",
            &["SHOP-7", "state: Doing", "1 secret removed", "Gaps"],
        ),
        (
            "diff 6f1c",
            &[
                "> modified  src/OrdersController.cs",
                "*    3       -",
                "+   Order Find",
            ],
        ),
        (
            "graph 6f1c",
            &["removed", "loadOrder requests GET /orders/{} (inferred"],
        ),
        (
            "usage",
            &[
                "model-1",
                "1,200",
                "$0.01",
                "1 call did not report",
                "not an invoice",
            ],
        ),
        (
            "reviews --limit 1",
            &["Remove the orders endpoint", "2 findings"],
        ),
    ] {
        let words: Vec<_> = command.split(' ').collect();
        assert_has(&program.run(&words).ends(0).out, parts);
    }
    program
        .run(&["diff", "6f1c", "src/Startup.cs", "--source", "orders"])
        .ends(0);
    let asked = turul.stub.asked(&format!("/v1/reviews/{FINISHED}/diff"));
    assert_eq!(asked[1].field("path").as_deref(), Some("src/Startup.cs"));
    program
        .run(&["graph", "6f1c", "--focus", "n1", "--depth", "3"])
        .ends(0);
    let asked = turul.stub.asked(&format!("/v1/reviews/{FINISHED}/graph"));
    assert_eq!(asked[1].field("focus").as_deref(), Some("n1"));
    program.run(&["diff", FAILED]).ends(1);
}

fn everything_is_available_as_json() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    for command in [
        "whoami",
        "status",
        "profiles",
        "accounts",
        "accounts list",
        "reviews",
        "show 6f1c",
        "show 7a2d",
        "context 6f1c",
        "diff 6f1c",
        "graph 6f1c",
        "evidence 6f1c",
        "usage",
        "usage 6f1c",
        "review 101 -p backend",
        "accounts link code",
        "accounts check",
        "logout",
    ] {
        let words: Vec<_> = command.split(' ').chain(["--json"]).collect();
        let answer = program.run(&words).ends(0).json();
        assert!(answer.is_object() || answer.is_array(), "{command}");
    }
}

fn failures_are_json_when_asked() {
    let turul = Turul::start();
    let program = Program::new(TURUL, turul.url());
    let failure = |ran: Ran| -> Value {
        assert_eq!(ran.out, "");
        serde_json::from_str(&ran.err).expect("a failure is JSON")
    };
    let error = failure(program.run(&["reviews", "--json"]).ends(3));
    assert_eq!(error["error"]["kind"], "not_signed_in");
    assert_eq!(error["error"]["hint"], "run \"turul login\"");
    program.run(&["login"]).ends(0);
    let hostile = Answer::error(403, "denied", "\u{202e}\u{1b}]0;x\u{7}");
    turul.world().answer("GET /v1/usage", hostile);
    let error = failure(program.run(&["usage", "--json"]).ends(4));
    assert_eq!(error["error"]["code"], "denied");
}

// --- uncommitted work ------------------------------------------------------------------

fn uncommitted_work_is_sent_along() {
    let turul = Turul::start();
    let mut program = signed_in(&turul);
    let repository = Repository::new(&[
        ("kept.py", "1\n"),
        ("changed.py", "1\n"),
        ("gone.py", "1\n"),
        ("old.py", "a long enough line to be recognised\n"),
    ]);
    let start = repository.git(&["rev-parse", "HEAD"]).trim().to_owned();
    repository.write("changed.py", "2\n");
    repository.write("new.py", "3\n");
    repository.write("image.png", [0, 159, 146, 150]);
    repository.remove("gone.py");
    repository.git(&["mv", "old.py", "moved.py"]);
    program.directory = repository.path().to_owned();

    let ran = program
        .run(&["review", "--uncommitted", "-p", "backend"])
        .ends(0);
    assert_has(
        &ran.err,
        &[
            "modified changed.py",
            "added    new.py",
            "deleted  gone.py",
            "moved.py (was old.py)",
            "not sent: image.png",
        ],
    );
    let sent = &calls(&turul, "POST", "/v1/reviews")[0];
    assert_eq!(sent["selection"], json!({"base": start, "head": start}));
    let mut paths: Vec<_> = sent["pending"].as_array().unwrap().iter().collect();
    paths.sort_by_key(|file| file["path"].as_str().map(str::to_owned));
    let paths: Vec<_> = paths.iter().map(|file| &file["path"]).collect();
    assert_eq!(
        paths,
        ["changed.py", "gone.py", "moved.py", "new.py", "old.py"]
    );

    program.directory = program.state().to_owned();
    let path = repository.path().to_string_lossy().into_owned();
    let elsewhere = [
        "review",
        "--pending",
        "--repo",
        &path,
        "-p",
        "backend",
        "--head",
        "HEAD",
        "--json",
    ];
    let answer = program.run(&elsewhere).ends(0).json();
    assert_eq!(answer["uncommitted"]["skipped"][0]["path"], "image.png");
    let sent = &calls(&turul, "POST", "/v1/reviews")[1];
    assert_eq!(sent["selection"], json!({"base": "HEAD", "head": "HEAD"}));
}

fn without_uncommitted_work_nothing_is_sent() {
    let turul = Turul::start();
    let mut program = signed_in(&turul);
    let repository = Repository::new(&[("kept.py", "1\n")]);
    program.directory = repository.path().to_owned();
    program
        .run(&["review", "--uncommitted", "-p", "backend"])
        .ends(2);
    program.directory = std::env::temp_dir();
    program
        .run(&["review", "--uncommitted", "-p", "backend"])
        .ends(2);
    assert!(calls(&turul, "POST", "/v1/reviews").is_empty());
}
