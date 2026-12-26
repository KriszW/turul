//! The real `turul` program against a pretend server.

use std::time::{Duration, Instant};

use serde_json::{Value, json};
use turul_testkit::browser::{browse, start};
use turul_testkit::program::{Program, Ran, assert_harmless, run};
use turul_testkit::questions::{ANSWERED, FOLLOWED, HIDDEN, UNANSWERED};
use turul_testkit::turul::{CLIENT_SECRET, Consent, FAILED, FINISHED, Outcome, WITHHELD, by_page};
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
        an_account_without_codes_is_linked_on_a_page,
        typed_credentials_come_from_standard_input_only,
        a_failing_account_does_not_stop_the_others,
        a_question_is_waited_for_and_answered,
        a_question_can_come_from_standard_input_and_go_on_from_another,
        names_are_shown_only_when_wanted_and_readable,
        questions_that_go_wrong_have_their_own_exit_code,
        waiting_for_an_answer_can_be_left_out_and_can_end_early,
        what_to_ask_must_be_clear,
        what_a_model_was_sent_can_be_read,
        everything_can_be_looked_up_without_a_model,
        what_was_found_is_shown_with_a_way_to_open_it,
        a_source_of_an_answer_is_opened_by_its_id,
        the_context_of_a_task_is_printed_for_an_agent,
        cancelling_finds_questions_and_reviews,
        a_review_is_waited_for_and_shown,
        reviews_that_go_wrong_have_their_own_exit_code,
        findings_decide_the_exit_code_only_when_asked,
        a_withheld_result_never_counts_as_clean,
        waiting_can_be_left_out_and_can_end_early,
        what_to_review_must_be_clear,
        everything_about_a_review_can_be_shown,
        everything_is_available_as_json,
        failures_are_json_when_asked,
        what_a_change_breaks_is_told,
        what_a_change_breaks_decides_the_exit_code_only_when_asked,
        uncommitted_work_is_compared,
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
    assert_has(&ran.out, &["Usage: turul", "ask", "review", "Exit codes:"]);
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
        "ask why --profile backend",
        "questions",
        "answer",
        "sent",
        "search refunds -p backend",
        "files a.py -p backend",
        "open SHOP-12 -p backend",
        "open e1",
        "related Order -p backend",
        "history refunds -p backend",
        "state -p backend",
        "rows requests -p backend",
        "sources -p backend",
        "context SHOP-12 -p backend",
        "review 102 --profile backend",
        "reviews",
        "show",
        "cancel latest",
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
    let ran: Vec<_> = running.into_iter().map(|one| one.finish()).collect();
    let spent: Vec<_> = turul.stub.asked("/login/token")[before..]
        .iter()
        .map(|request| request.field("refresh_token"))
        .collect();
    assert_eq!(spent.len(), 1, "{spent:?}");
    for one in ran {
        one.ends(0);
    }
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

fn an_account_without_codes_is_linked_on_a_page() {
    let turul = Turul::start();
    turul.world().accounts.push(by_page());
    let program = signed_in(&turul);
    // The secret of the program is no use to a person, so it is not shown to one.
    let ran = program.run(&["accounts", "--json"]).ends(0);
    assert!(ran.out.contains("/provider/page") && !ran.out.contains(CLIENT_SECRET));

    let mut link = program.start(&["accounts", "link", "mail"]);
    let said = link.says("Waiting for you to agree. The page lasts 10 minutes.");
    assert_has(&said, &["To link mail, open", "on this computer"]);
    assert!(!said.contains("code"), "{said}");
    assert!(browse(start(&said).expect("an address")).contains("go back to Turul"));
    let ran = link.finish().ends(0);
    assert_has(&ran.out, &["mail: linked"]);
    assert_eq!(calls(&turul, "PUT", "/v1/accounts/mail").len(), 1);

    turul.world().consent = Consent::Refuse;
    let mut link = program.start(&["accounts", "link", "mail"]);
    browse(start(&link.says("Waiting for you")).expect("an address"));
    let ran = link.finish().ends(4);
    assert_has(&ran.err, &["the sign-in was refused"]);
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

// --- questions -------------------------------------------------------------------------

const ASK: [&str; 8] = [
    "ask", "Who", "may", "cancel", "an", "order?", "-p", "backend",
];

fn a_question_is_waited_for_and_answered() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let command = [
        &ASK[..],
        &["--with", "SHOP-12", "-w", "docs/cancel.md"],
        &["--submission-key", "one-question"],
    ]
    .concat();
    let ran = program.run(&command).ends(0);
    assert_harmless(&ran.out);
    assert_harmless(&ran.err);
    assert_has(
        &ran.err,
        &["has been accepted", "running: search: order cancel"],
    );
    assert_has(
        &ran.out,
        &[
            "Who may cancel an order?\n",
            "answered, 1 gap in what was looked at \u{b7} backend",
            "  Only staff may cancel an order. [e1, e2]\n",
            "  Ilona Varga",
            "reported that a stranger cancelled hers. [e1]",
            "Not known\n  Nothing says since when.",
            "  e1  work-item SHOP-12 in tickets: A stranger cancelled (2026-03-01",
            "  e2  file docs/cancel.md:3-9 in orders\n",
            "- builds: the build server did not answer",
            "model-1 was asked 2 times and shown 3 things.",
            "1 statement was left out",
            "turul open e1 --of ",
        ],
    );
    assert!(!ran.out.contains("<person:"));
    let request = &turul.stub.asked("/v1/questions")[0];
    assert_eq!(request.header("idempotency-key"), Some("one-question"));
    assert_eq!(
        request.json(),
        json!({
            "profile": "backend", "question": "Who may cancel an order?",
            "lookups": [{"tool": "open", "reference": "SHOP-12"},
                {"tool": "open", "reference": "docs/cancel.md"}],
        })
    );
    let again = program.run(&["answer"]).ends(0).out;
    assert_eq!(again, ran.out);
    // Something that is not there is an answer as well.
    turul.world().outcome = Outcome::Clean;
    let ran = program.run(&ASK).ends(0);
    assert_has(
        &ran.out,
        &["not found", "does not answer this", "No source says"],
    );
    assert!(!ran.out.contains("Sources") && !ran.out.contains("turul open"));
}

fn a_question_can_come_from_standard_input_and_go_on_from_another() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    // Nobody has to repeat the profile of a conversation.
    let command = ["ask", "--follow", &ANSWERED[..6], "--json"];
    let written = "And who\ndecided \"that\"?\r\n";
    let answer = program.run_with(&command, written).ends(0).json();
    assert_eq!(answer["conversation"], ANSWERED);
    assert_eq!(
        answer["names"]["names"]["<email:1>"],
        "ilona@customer.example"
    );
    let sent = &calls(&turul, "POST", "/v1/questions")[0];
    assert_eq!(
        *sent,
        json!({"profile": "backend", "follows": ANSWERED,
            "question": "And who\ndecided \"that\"?"})
    );
    let ran = program.run(&["ask", "-f", "latest", "-p", "rules-only", "Why?"]);
    ran.ends(0);
    let sent = &calls(&turul, "POST", "/v1/questions")[1];
    assert_eq!(sent["follows"], answer["id"]);
    assert_eq!(sent["profile"], "rules-only");

    turul.world().outcome = Outcome::Endless;
    program.run(&[&ASK[..], &["--no-wait"]].concat()).ends(0);
    let early = program.run(&["ask", "-f", "latest", "Why?"]).ends(1);
    assert_has(&early.err, &["no answer yet"]);
}

fn names_are_shown_only_when_wanted_and_readable() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let hidden = "<person:1> reported that a stranger cancelled hers.";
    let names = format!("/v1/questions/{ANSWERED}/names");
    let ran = program.run(&["answer", ANSWERED, "--no-names"]).ends(0);
    assert_has(&ran.out, &[hidden]);
    let answer = program.run(&["answer", ANSWERED, "--no-names", "--json"]);
    let answer = answer.ends(0).json();
    assert_eq!(answer.get("names"), None);
    // An answer without tokens needs no names.
    program.run(&["answer", FOLLOWED]).ends(0);
    assert!(turul.stub.asked(&names).is_empty());

    for failure in [
        Answer::error(503, "unavailable", "the tickets are down \u{1b}[2J"),
        Answer::error(403, "account_expired", "sign in to tickets again"),
    ] {
        let route = format!("GET {names}");
        turul.world().answer(&route, failure);
        let ran = program.run(&["answer", ANSWERED]).ends(0);
        assert_has(&ran.out, &[hidden, "Only staff may cancel an order."]);
        assert_has(&ran.err, &["Some names could not be read.", "tickets"]);
        assert_harmless(&ran.err);
        let answer = program.run(&["answer", ANSWERED, "--json"]).ends(0).json();
        assert_eq!(answer["names"]["names"], json!({}));
        assert!(
            answer["names"]["gaps"][0]
                .as_str()
                .unwrap()
                .contains("tickets")
        );
    }
}

fn questions_that_go_wrong_have_their_own_exit_code() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    turul.world().outcome = Outcome::Failure;
    let ran = program.run(&ASK).ends(6);
    assert_has(&ran.out, &["failed: the model service failed"]);
    // Showing it works, and waiting for it does not give an answer.
    program.run(&["answer", UNANSWERED]).ends(0);
    let ran = program.run(&["answer", UNANSWERED, "--wait"]).ends(6);
    assert_has(&ran.out, &["failed: the model declined to answer"]);
    assert_harmless(&ran.out);
    // Nobody may take an answer that is hidden from them for "not found".
    let ran = program.run(&["answer", HIDDEN]).ends(4);
    assert_has(&ran.out, &["(title withheld)", "details withheld"]);
    assert!(!ran.out.contains("not found"));
    program.run(&["answer", HIDDEN, "--wait"]).ends(4);
    program.run(&["answer", UNANSWERED, "--shown"]).ends(0);
    program.run(&["sent", UNANSWERED]).ends(1);
    program.run(&["answer", "ffffffff"]).ends(1);

    let refused = Answer::error(403, "account_not_linked", "link models first");
    turul.world().answer("POST /v1/questions", refused);
    let ran = program.run(&ASK).ends(4);
    assert_has(&ran.err, &["link models first", "turul accounts link"]);
}

fn waiting_for_an_answer_can_be_left_out_and_can_end_early() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    turul.world().outcome = Outcome::Endless;
    let id = program
        .run(&[&ASK[..], &["--no-wait"]].concat())
        .ends(0)
        .out;
    assert_eq!(id.trim().len(), 36);
    let start = Instant::now();
    let ran = program.run(&["answer", id.trim(), "--wait", "--timeout", "1s"]);
    let ran = ran.ends(5);
    assert!(start.elapsed() < Duration::from_secs(20));
    assert_has(&ran.err, &["still running", "turul answer --wait"]);
    assert_has(&program.run(&["answer"]).ends(0).out, &["running: search"]);

    let mut waiting = program.start(&["answer", "--wait"]);
    waiting.says("running");
    let ran = program.run(&["cancel", &id[..8]]).ends(0);
    assert_has(&ran.out, &["Question", "has been cancelled"]);
    assert_has(&waiting.finish().ends(6).out, &["cancelled"]);
    program.run(&["cancel", id.trim()]).ends(1);
}

fn what_to_ask_must_be_clear() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    for nothing in ["", " \n\t\n"] {
        let ran = program.run_with(&["ask", "-p", "backend"], nothing).ends(2);
        assert_has(&ran.err, &["the question is empty"]);
    }
    let long = "x".repeat(70_000);
    let ran = program.run_with(&["ask", "-p", "backend"], &long).ends(2);
    assert_has(&ran.err, &["at most 8000"]);
    let ran = program.run(&["ask", "Why?"]).ends(2);
    assert_has(&ran.err, &["backend, rules-only"]);
    let many = ["-w", "A-1"].repeat(7);
    program.run(&[&ASK[..], &many].concat()).ends(2);
    program.run(&["ask", "-f", "ffffffff", "Why?"]).ends(1);
    assert!(calls(&turul, "POST", "/v1/questions").is_empty());
    turul.world().profiles.truncate(1);
    program.run(&["ask", "Why?"]).ends(0);
}

fn what_a_model_was_sent_can_be_read() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    // The last request has everything, so it is the one to read.
    let ran = program.run(&["sent", ANSWERED]).ends(0);
    assert_has(&ran.out, &["Question\nWho may cancel an order?"]);
    assert_has(&ran.err, &["request 2 of 2 for question 9c4f3085"]);
    assert_harmless(&ran.out);
    let first = program.run(&["sent", ANSWERED, "--step", "1", "--json"]);
    assert_eq!(first.ends(0).json()["step"], 1);
    program.run(&["sent", ANSWERED, "--step", "3"]).ends(1);

    let ran = program.run(&["answer", ANSWERED, "--shown"]).ends(0);
    assert_has(
        &ran.out,
        &[
            "Shown to the model  3 things",
            "e1  step 1: work-item SHOP-12 in tickets: A stranger cancelled",
            "e3  step 2: rows requests in logs",
        ],
    );
    let shown = program.run(&["answer", ANSWERED, "--shown", "--json"]);
    let shown = shown.ends(0).json();
    assert_eq!(
        shown["shown"][0]["text"],
        "<person:1> writes from <email:1>."
    );
}

// --- looking things up -----------------------------------------------------------------

fn everything_can_be_looked_up_without_a_model() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let look = |words: &[&str], lookup: Value| {
        let before = calls(&turul, "POST", "/v1/lookups").len();
        program.run(&[words, &["-p", "backend"]].concat()).ends(0);
        let sent = calls(&turul, "POST", "/v1/lookups");
        assert_eq!(sent.len(), before + 1);
        assert_eq!(
            sent[before],
            json!({"profile": "backend", "lookup": lookup})
        );
    };
    look(
        &[
            "search", "order", "cancel", "-s", "orders", "--source", "tickets",
        ],
        json!({"tool": "search", "about": "order cancel", "sources": ["orders", "tickets"]}),
    );
    look(
        &[
            "search",
            "refunds",
            "--since",
            "2026-01-31",
            "--until",
            "2026-02-01T00:00:00+01:00",
        ],
        json!({"tool": "search", "about": "refunds", "since": "2026-01-31",
            "until": "2026-01-31T23:00:00Z"}),
    );
    look(
        &["files", "*.sql"],
        json!({"tool": "files", "about": "*.sql"}),
    );
    look(
        &["open", "change", "102"],
        json!({"tool": "open", "reference": "change 102"}),
    );
    look(
        &[
            "open",
            "docs/a.md",
            "--lines",
            "3-9",
            "--about",
            "staff",
            "--revision",
            "v1",
        ],
        json!({"tool": "open", "reference": "docs/a.md", "first": 3, "last": 9,
            "about": "staff", "revision": "v1"}),
    );
    look(
        &["related", "OrderPlaced"],
        json!({"tool": "related", "about": "OrderPlaced"}),
    );
    look(
        &["history", "--file", "src/a.cs"],
        json!({"tool": "history", "reference": "src/a.cs"}),
    );
    look(&["state"], json!({"tool": "state"}));
    look(
        &[
            "rows",
            "requests",
            "--filter",
            "Status=500",
            "-f",
            "DurationMs>1000",
            "--group",
            "Operation",
            "--about",
            "Timeout",
        ],
        json!({"tool": "rows", "table": "requests", "about": "Timeout", "group": ["Operation"],
            "filters": [{"field": "Status", "op": "is", "value": "500"},
                {"field": "DurationMs", "op": "over", "value": "1000"}]}),
    );
    let ran = program.run(&["sources", "-p", "backend"]).ends(0);
    assert_has(
        &ran.out,
        &[
            "## tickets (jira)",
            "table \"requests\"",
            "builds: the build server",
        ],
    );
    assert_harmless(&ran.out);
    let ran = program.run(&["search", "refunds"]).ends(2);
    assert_has(&ran.err, &["backend, rules-only"]);
}

fn what_was_found_is_shown_with_a_way_to_open_it() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let ran = program.run(&["search", "cancel", "-p", "backend"]).ends(0);
    assert_harmless(&ran.out);
    assert_has(
        &ran.out,
        &[
            "work-item SHOP-12 in tickets\n  A stranger cancelled\n",
            "  https://tickets.example/SHOP-12\n  points: 3\n  state: Done\n",
            "  | Ilona Varga writes.",
            "  turul open SHOP-12 --source tickets --profile backend\n",
            "file docs/cancel.md:3-9 in orders\n",
            "  turul open docs/cancel.md --source orders --lines 3-9 --profile backend\n",
        ],
    );
    let ran = program.run(&["open", "SHOP-12", "-p", "backend"]).ends(0);
    assert!(!ran.out.contains("turul open"));
    let ran = program.run(&["rows", "requests", "-p", "backend"]).ends(0);
    assert_has(
        &ran.out,
        &["  Caller       Status\n  Ilona Varga  500\n  none         500\n"],
    );

    let ran = program
        .run(&["related", "Nothing", "-p", "backend"])
        .ends(0);
    assert_has(
        &ran.out,
        &["Nothing was found.", "Gaps", "not visible to you"],
    );
    let busy = Answer::error(503, "unavailable", "the server is stopping");
    turul.world().answer("POST /v1/lookups", busy);
    program.run(&["state", "-p", "backend"]).ends(5);
}

fn a_source_of_an_answer_is_opened_by_its_id() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let ran = program.run(&["open", "e2", "--of", &ANSWERED[..8]]).ends(0);
    assert_has(
        &ran.out,
        &["file docs/cancel.md:3-9 in orders", "Only staff"],
    );
    assert_has(&ran.err, &["This is e2 of question 9c4f3085"]);
    program.run(&["open", "e9", "--of", ANSWERED]).ends(1);
    let ran = program.run(&["open", "SHOP-12", "--of", ANSWERED]).ends(2);
    assert_has(&ran.err, &["such as e1"]);
    // Right after an answer, its ID is enough.
    program.run(&ASK).ends(0);
    let ran = program.run(&["open", "e1", "--json"]).ends(0);
    assert_eq!(ran.json()["items"][0]["place"], "SHOP-12");
    assert!(calls(&turul, "POST", "/v1/lookups").is_empty());
}

fn the_context_of_a_task_is_printed_for_an_agent() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let ran = program
        .run(&["context", "SHOP-12", "-p", "backend", "--most", "5000"])
        .ends(0);
    assert_harmless(&ran.out);
    assert_has(
        &ran.out,
        &[
            "## e1: work-item SHOP-12 in tickets",
            "<person:1> writes",
            "Found as well",
        ],
    );
    assert!(!ran.out.contains("Varga"));
    let ran = program.run_with(&["context", "-p", "backend", "--json"], "Fix it\n");
    assert_eq!(ran.ends(0).json()["evidence"][0]["id"], "e1");
    let sent = calls(&turul, "POST", "/v1/agents/context");
    assert_eq!(sent[0]["task"], "SHOP-12");
    assert_eq!(sent[0]["most"], 5000);
    assert_eq!(sent[1]["task"], "Fix it");
    assert_ne!(sent[0]["session"], sent[1]["session"]);
    program.run(&["context", "-p", "backend"]).ends(2);
    let ran = program.run(&["context", "SHOP-12", "-p", "backend", "--most", "10"]);
    assert_has(&ran.ends(2).err, &["1000 to 400000"]);
}

fn cancelling_finds_questions_and_reviews() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    turul.world().outcome = Outcome::Endless;
    let review = ["review", "102", "-p", "backend", "--no-wait"];
    let review = program.run(&review).ends(0).out;
    let question = program
        .run(&[&ASK[..], &["--no-wait"]].concat())
        .ends(0)
        .out;
    let ran = program.run(&["cancel", review.trim()]).ends(0);
    assert_has(&ran.out, &["Review", "has been cancelled"]);
    let ran = program.run(&["cancel", question.trim(), "--json"]).ends(0);
    assert_eq!(ran.json()["id"], question.trim());
    program.run(&["cancel", "ffffffff"]).ends(1);
    program.run(&["usage", ANSWERED]).ends(0);
    let asked = turul.stub.asked("/v1/usage");
    assert_eq!(asked[0].field("review").as_deref(), Some(ANSWERED));
    for gone in ["GET /v1/questions", "GET /v1/reviews"] {
        turul
            .world()
            .answer(gone, Answer::error(503, "unavailable", "gone"));
        program.run(&["cancel", "latest"]).ends(5);
    }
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
            "questions",
            &[
                "And who decided that?",
                "not found",
                "answered",
                "(title withheld)",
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
        "questions",
        "answer 9c4f",
        "answer be61",
        "sent 9c4f",
        "search cancel -p backend",
        "open SHOP-12 -p backend",
        "open e1 --of 9c4f",
        "sources -p backend",
        "context SHOP-12 -p backend",
        "impact 101 -p backend",
        "ask why -p backend",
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

// --- what a change breaks ---------------------------------------------------------------

fn what_a_change_breaks_is_told() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let ran = program.run(&["impact", "101", "-p", "backend"]).ends(0);
    assert_harmless(&ran.out);
    assert_has(
        &ran.out,
        &[
            "comparison 101 in orders\n  Impact of 101\n",
            "field orderId",
            "HIGH shipping expects the field orderId, which is gone\n  src/worker.ts in shipping, \
             proven\n",
            "  |     message.orderId\n",
        ],
    );
    assert!(!ran.out.contains("string OrderId"), "{}", ran.out);
    let words = [
        "impact",
        "commit",
        "1a2b3c4",
        "--source",
        "orders",
        "--with",
        "7 in shipping",
        "--with",
        "next in ledger",
        "--base",
        "release",
        "--lines",
        "-p",
        "backend",
    ];
    assert_has(&program.run(&words).ends(0).out, &["-  string OrderId"]);
    let sent = calls(&turul, "POST", "/v1/lookups");
    assert_eq!(
        sent[0],
        json!({"profile": "backend", "lookup": {"tool": "impact", "reference": "101"}})
    );
    assert_eq!(
        sent[1]["lookup"],
        json!({"tool": "impact", "revision": "release",
            "reference": "commit 1a2b3c4 in orders, 7 in shipping, next in ledger"})
    );
}

fn what_a_change_breaks_decides_the_exit_code_only_when_asked() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let impact = |change: &str, level: &str, code: i32| {
        let words = ["impact", change, "-p", "backend", "--fail-on", level];
        program.run(&words).ends(code)
    };
    assert_has(&impact("101", "high", 7).out, &["which is gone"]);
    impact("101", "low", 7);
    impact("101", "critical", 0);
    impact("103", "low", 0);
    // What was not compared is not harmless, but that is only a mistake for a script.
    let ran = impact("404", "critical", 1);
    assert_has(&ran.out, &["Nothing was found.", "not visible to you"]);
    assert_has(&ran.err, &["nobody can tell"]);
    program.run(&["impact", "404", "-p", "backend"]).ends(0);
    let gone = Answer::error(503, "unavailable", "the server is stopping");
    turul.world().answer("POST /v1/lookups", gone);
    impact("103", "low", 5);
}

fn uncommitted_work_is_compared() {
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
        .run(&["impact", "--uncommitted", "-p", "backend"])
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
    assert_has(&ran.out, &["which is gone"]);
    let sent = &calls(&turul, "POST", "/v1/lookups")[0];
    let reference = format!("commit {start}");
    assert_eq!(
        sent["lookup"],
        json!({"tool": "impact", "reference": reference})
    );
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
        "impact",
        "-u",
        "--repo",
        &path,
        "-s",
        "orders",
        "--with",
        "7 in shipping",
        "-p",
        "backend",
        "--json",
    ];
    let answer = program.run(&elsewhere).ends(0).json();
    assert_eq!(answer["uncommitted"]["skipped"][0]["path"], "image.png");
    assert_eq!(answer["items"][2]["kind"], "diff");
    let sent = &calls(&turul, "POST", "/v1/lookups")[1];
    assert_eq!(
        sent["lookup"]["reference"],
        format!("{reference} in orders, 7 in shipping")
    );
}

fn without_uncommitted_work_nothing_is_sent() {
    let turul = Turul::start();
    let mut program = signed_in(&turul);
    let repository = Repository::new(&[("kept.py", "1\n")]);
    let work = ["impact", "--uncommitted", "-p", "backend"];
    program.directory = repository.path().to_owned();
    let ran = program.run(&work).ends(2);
    assert_has(&ran.err, &["no uncommitted work"]);
    program.directory = std::env::temp_dir();
    program.run(&work).ends(2);
    let ran = program.run(&["impact", "-p", "backend"]).ends(2);
    assert_has(&ran.err, &["CHANGE"]);
    assert!(calls(&turul, "POST", "/v1/lookups").is_empty());
}
