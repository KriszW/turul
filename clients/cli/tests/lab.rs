//! Journeys of the real `turul` program through the real server of the lab. They are
//! ignored unless `TURUL_TEST_LAB_URL` names a running lab.

use std::path::Path;
use std::process::Command;
use std::time::Duration;

use serde_json::{Value, json};
use turul_testkit::lab::{self, Lab, credential, until};
use turul_testkit::program::{Program, Ran, assert_harmless, run};
use turul_testkit::trials;

const TURUL: &str = env!("CARGO_BIN_EXE_turul");
const ROOT: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../..");
/// Marks of the lab's tokens, which must never be printed.
const TOKENS: [&str; 4] = ["eyJ", "refresh.", "sim-", "simulated-"];

fn main() {
    run(trials!(
        lab::is_on();
        from_signing_in_to_reading_every_part_of_a_review,
        uncommitted_work_is_reviewed_before_anybody_else_sees_it,
        people_only_get_what_they_may_see,
        a_sign_in_can_be_refused,
        losing_access_closes_old_reviews,
        failed_and_stopped_reviews_end_differently,
        an_outage_is_not_a_failed_review,
        sign_ins_are_renewed_by_many_programs_at_once,
        a_coding_agent_reads_only_evidence,
    ));
}

#[track_caller]
fn has(text: &str, wanted: &[&str]) {
    for wanted in wanted {
        assert!(text.contains(wanted), "no {wanted:?} in:\n{text}");
    }
}

#[track_caller]
fn tells_no_token(ran: &Ran) {
    for token in TOKENS {
        assert!(!ran.out.contains(token) && !ran.err.contains(token));
    }
}

/// The newest review, for programs.
fn latest(program: &Program) -> Value {
    program.run(&["show", "--json"]).ends(0).json()
}

fn id(review: &Value) -> String {
    review["id"].as_str().expect("reviews have IDs").to_owned()
}

fn from_signing_in_to_reading_every_part_of_a_review() {
    let lab = Lab::start();
    let nobody = lab.program(TURUL);
    has(
        &nobody.run(&["status"]).ends(0).out,
        &["is ready", "Not signed in"],
    );
    has(&nobody.run(&["reviews"]).ends(3).err, &["turul login"]);
    let error = nobody.run(&["reviews", "--json"]).ends(3).error();
    assert_eq!(error["code"], "unauthenticated");

    let alice = lab.signed_in(TURUL, "alice");
    has(&alice.run(&["whoami"]).ends(0).out, &["alice", "backend"]);
    let refused = alice.run(&["review", "102", "-p", "backend"]).ends(4);
    has(&refused.err, &["orders", "turul accounts link"]);

    // Without names every missing account is linked, and those of one provider together.
    let mut link = alice.start(&["accounts", "link"]);
    let sign_ins = lab.agree_to_all(&mut link, "alice");
    let ran = link.finish().ends(2);
    tells_no_token(&ran);
    has(&ran.out, &["orders: linked", "search: linked"]);
    has(&ran.err, &["aws: needs a typed credential"]);
    assert!(sign_ins < ran.out.lines().count(), "{}", ran.err);
    for account in ["aws", "personal"] {
        let typed = credential(account, "alice");
        let ran = alice.run_with(&["accounts", "link", account], &typed);
        tells_no_token(&ran.ends(0));
    }
    let ran = alice.run(&["accounts", "check"]).ends(0);
    assert_eq!(ran.out.matches(": works").count(), 20);
    let accounts = alice.run(&["accounts", "--json"]).ends(0).json();
    let accounts = accounts.as_array().expect("a list");
    assert!(accounts.iter().all(|account| account["linked"] == true));

    let ran = alice
        .run(&[
            "review",
            "102",
            "--profile",
            "backend",
            "--ticket",
            "SHOP-12",
            "--fail-on",
            "high",
        ])
        .ends(7);
    has(&ran.err, &["has been accepted"]);
    has(
        &ran.out,
        &[
            "authorization_removed",
            "CRITICAL",
            "src/OrdersController.cs:33",
            "Limits",
            "not reviewed for",
        ],
    );
    let review = latest(&alice);
    assert_eq!(review["state"], "completed");
    has(&alice.run(&["reviews"]).ends(0).out, &[&id(&review)[..8]]);
    let context = alice.run(&["context", &id(&review)]).ends(0);
    has(&context.out, &["SHOP-12", "Build 17", "secrets removed"]);
    let diff = alice.run(&["diff"]).ends(0);
    has(&diff.out, &["src/OrdersController.cs", "[Authorize]"]);
    let graph = alice.run(&["graph"]).ends(0);
    has(&graph.out, &["OrdersController.Cancel calls OrderService"]);
    let nodes = alice.run(&["graph", "--json"]).ends(0).json();
    let focus = nodes["nodes"][0]["id"].as_str().expect("a node");
    let near = alice.run(&["graph", "--focus", focus, "--depth", "1", "--json"]);
    let near = near.ends(0).json();
    let size = |graph: &Value| graph["nodes"].as_array().map_or(0, Vec::len);
    assert!((1..size(&nodes)).contains(&size(&near)));
    has(
        &alice.run(&["usage", "latest"]).ends(0).out,
        &["claude-", "not an invoice"],
    );
    for command in [
        "context", "diff", "evidence", "usage", "reviews", "profiles",
    ] {
        tells_no_token(&alice.run(&[command, "--json"]).ends(0));
    }

    has(&alice.run(&["logout"]).ends(0).out, &["Signed out"]);
    alice.run(&["reviews"]).ends(3);
}

fn uncommitted_work_is_reviewed_before_anybody_else_sees_it() {
    let lab = Lab::start();
    let mut alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    let repository = lab::shop();
    alice.directory = repository.path().to_owned();
    // The revisions of the lab are not commits, so its names are used on both sides.
    let command = [
        "review",
        "--base",
        "main",
        "--head",
        "main",
        "-u",
        "-p",
        "rules-only",
        "--fail-on",
        "critical",
    ];
    has(&alice.run(&command).ends(2).err, &["no uncommitted"]);

    let edited = lab::shop_file("change-102/files/src/OrdersController.cs");
    repository.write("src/OrdersController.cs", &edited);
    repository.write("src/Refund.cs", "public class Refund { }\n");
    repository.write("logo.png", [0x89, b'P', 0, 1]);
    repository.remove("docs/ordering.md");
    repository.git(&["mv", "src/PlaceOrder.cs", "src/NewOrder.cs"]);
    let ran = alice.run(&command).ends(7);
    has(
        &ran.err,
        &[
            "modified src/OrdersController.cs",
            "added    src/Refund.cs",
            "deleted  docs/ordering.md",
            "src/NewOrder.cs (was src/PlaceOrder.cs)",
            "not sent: logo.png",
        ],
    );
    has(&ran.out, &["authorization_removed"]);
    let diff = alice.run(&["diff", "--json"]).ends(0).json();
    let status = |path: &str| {
        let mut files = diff["files"].as_array().expect("a list").iter();
        let found = files.find(|file| file["path"] == path);
        found.map_or(Value::Null, |file| file["status"].clone())
    };
    assert_eq!(status("src/OrdersController.cs"), "modified");
    assert_eq!(status("src/Refund.cs"), "added");
    assert_eq!(status("docs/ordering.md"), "removed");
    assert_eq!(status("logo.png"), Value::Null);
    has(
        &alice.run(&["diff", "latest", "src/Refund.cs"]).ends(0).out,
        &["public class Refund"],
    );
}

fn people_only_get_what_they_may_see() {
    let lab = Lab::start();
    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    let command = ["review", "101", "-p", "rules-only"];
    alice.run(&command).ends(0);
    let review = id(&latest(&alice));

    let bob = lab.signed_in(TURUL, "bob");
    lab.link(&bob, "bob", &["orders", "shipping", "storefront"]);
    let checked = bob.run(&["accounts", "check"]).ends(4);
    has(&checked.out, &["orders: works", "shipping: works"]);
    has(&checked.err, &["storefront"]);
    let failed = bob.run(&command).ends(6);
    has(&failed.out, &["failed: storefront"]);
    assert!(!failed.out.contains("Rename the customer field"));
    // Reviews are personal, so a stranger cannot even tell that one exists.
    let stranger = bob.run(&["show", &review, "--json"]).ends(1).error();
    assert_eq!(stranger["code"], "not_found");
    bob.run(&["evidence", &review]).ends(1);
    bob.run(&["cancel", &review]).ends(1);

    let eve = lab.signed_in(TURUL, "eve");
    has(&eve.run(&["whoami"]).ends(0).out, &["eve", "none"]);
    has(
        &eve.run(&["accounts"]).ends(0).out,
        &["no accounts for you"],
    );
    let denied = eve.run(&["review", "101", "-p", "backend", "--json"]);
    assert_eq!(denied.ends(4).error()["code"], "profile_denied");
}

fn a_sign_in_can_be_refused() {
    let lab = Lab::start();
    let program = lab.program(TURUL);
    let mut login = program.start(&["login"]);
    lab.agree(&login.says("Waiting for you"), "");
    has(&login.finish().ends(4).err, &["refused"]);
    program.run(&["reviews"]).ends(3);

    let alice = lab.signed_in(TURUL, "alice");
    let mut link = alice.start(&["accounts", "link", "tickets"]);
    lab.agree(&link.says("Waiting for you"), "");
    has(&link.finish().ends(4).err, &["refused"]);
    let accounts = alice.run(&["accounts", "--json"]).ends(0).json();
    let accounts = accounts.as_array().expect("a list");
    assert!(accounts.iter().all(|account| account["linked"] == false));
}

fn losing_access_closes_old_reviews() {
    let lab = Lab::start();
    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    alice.run(&["review", "102", "-p", "rules-only"]).ends(0);
    let review = id(&latest(&alice));
    let row = || {
        let reviews = alice.run(&["reviews", "--json"]).ends(0).json();
        let mut rows = reviews["reviews"].as_array().expect("a list").iter();
        rows.find(|row| row["id"] == *review)
            .expect("it is listed")
            .clone()
    };

    lab.grant("somebody-else");
    alice.run(&["show", &review]).ends(4);
    alice.run(&["evidence", &review]).ends(4);
    assert_eq!(row()["withheld"], true);
    assert_eq!(row()["findings"], Value::Null);
    let listed = alice.run(&["reviews"]).ends(0).out;
    has(&listed, &["(title withheld)", "details withheld"]);
    lab.grant("engineers");
    alice.run(&["show", &review]).ends(0);

    // A provider that shuts somebody out is noticed when the last answer is a minute old.
    lab.control("deny", &json!({"user": "alice", "resource": "orders"}));
    until("the provider was asked again", 90, || {
        alice.run(&["show", &review]).code == 4
    });
    assert_eq!(row()["withheld"], true);
    alice.run(&["accounts", "check", "orders"]).ends(4);
}

fn failed_and_stopped_reviews_end_differently() {
    let lab = Lab::start();
    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &[]);

    lab.control("fail", &json!({"path": "^/jira", "status": 500}));
    let command = ["review", "102", "-p", "backend", "-t", "SHOP-12"];
    has(&alice.run(&command).ends(0).out, &["Gaps", "tickets"]);
    lab.control("recover", &json!({}));

    lab.control(
        "fail",
        &json!({"path": "^/gitlab.*shipping", "status": 503}),
    );
    let failed = alice.run(&command).ends(6);
    has(&failed.out, &["failed: shipping"]);
    alice.run(&["evidence"]).ends(1);
    lab.control("recover", &json!({}));

    lab.control("fail", &json!({"path": "^/anthropic", "delay": 4}));
    let mut waiting = alice.start(&command);
    waiting.says("running");
    has(
        &alice.run(&["cancel", "latest"]).ends(0).out,
        &["has been cancelled"],
    );
    has(&waiting.finish().ends(6).out, &["cancelled"]);
    let again = alice.run(&["cancel", "latest", "--json"]).ends(1);
    assert_eq!(again.error()["code"], "conflict");
}

fn an_outage_is_not_a_failed_review() {
    let lab = Lab::start();
    let relay = lab.relay();
    let mut alice = lab.program(TURUL);
    alice.set("TURUL_SERVER", &relay.url);
    lab.sign_in(&alice, "alice");
    lab.link(&alice, "alice", &[]);

    lab.control("fail", &json!({"path": "^/anthropic", "delay": 3}));
    let mut waiting = alice.start(&["review", "102", "-p", "backend", "--timeout", "8s"]);
    waiting.says("running");
    relay.cut();
    let ran = waiting.finish().ends(5);
    has(&ran.err, &["running"]);
    let error = alice.run(&["reviews", "--json"]).ends(5).error();
    assert_eq!(error["kind"], "unavailable");
    let status = alice.run(&["status"]).ends(5);
    has(&status.err, &["127.0.0.1"]);

    // The review went on without anybody watching, and nobody has to sign in again.
    relay.mend();
    let shown = alice.run(&["show", "--wait", "--timeout", "60s"]).ends(0);
    has(&shown.out, &["authorization_removed"]);
}

fn sign_ins_are_renewed_by_many_programs_at_once() {
    let lab = Lab::start();
    // Every request finds the token about to end. Each refresh token works only once.
    lab.control("live", &json!({"token_lifetime": 2}));
    let alice = lab.signed_in(TURUL, "alice");
    for _ in 0..3 {
        let running: Vec<_> = (0..6).map(|_| alice.start(&["whoami"])).collect();
        for running in running {
            tells_no_token(&running.finish().ends(0));
        }
    }
    let renewals = lab.requests("^/oidc/token").len();
    assert!(renewals > 6, "only {renewals} renewals");

    // The provider ends the sign-in, for example because somebody left.
    lab.control("reset", &json!({}));
    std::thread::sleep(Duration::from_secs(2));
    has(&alice.run(&["whoami"]).ends(3).err, &["turul login"]);
    has(&alice.run(&["status"]).ends(0).out, &["Not signed in"]);
}

/// Runs the official MCP client, which starts the program like a coding agent does.
fn agent(program: &Program, calls: &[Value]) -> Value {
    let python =
        ["Scripts/python.exe", "bin/python"].map(|path| Path::new(ROOT).join(".venv").join(path));
    let python = python.into_iter().find(|path| path.exists());
    let installed = if cfg!(windows) { "python" } else { "python3" };
    let output = Command::new(python.unwrap_or_else(|| installed.into()))
        .arg(concat!(env!("CARGO_MANIFEST_DIR"), "/tests/agent.py"))
        .arg(TURUL)
        .args(calls.iter().map(Value::to_string))
        .envs(program.variables.iter().map(|(name, value)| (name, value)))
        .output()
        .expect("Python with the package `mcp` is installed");
    let text = String::from_utf8(output.stdout).expect("JSON is text");
    let error = String::from_utf8_lossy(&output.stderr);
    assert!(output.status.success(), "{error}");
    assert_harmless(&error);
    serde_json::from_str(&text).expect("the client prints JSON")
}

fn a_coding_agent_reads_only_evidence() {
    let lab = Lab::start();
    let nobody = lab.program(TURUL);
    let refused = agent(&nobody, &[json!({})]);
    assert_eq!(refused["answers"][0]["isError"], true);
    has(&refused.to_string(), &["turul login"]);

    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    alice.run(&["review", "102", "-p", "rules-only"]).ends(0);
    let review = id(&latest(&alice));
    let evidence = alice.run(&["evidence", &review]).ends(0).json();
    let found = agent(&alice, &[json!({}), json!({ "review": review })]);
    assert_eq!(found["tools"].as_array().map(Vec::len), Some(1));
    assert_eq!(found["tools"][0]["name"], "review_evidence");
    for answer in found["answers"].as_array().expect("a list") {
        assert_ne!(answer["isError"], true);
        assert_eq!(answer["structuredContent"], evidence);
    }
    let told = found["answers"].to_string();
    let private = ["Orders", "Cancel", ".cs", "shipping", "customers", "alice"];
    for word in private.iter().chain(&TOKENS) {
        assert!(!told.contains(word), "{word} in {told}");
    }

    let bob = lab.signed_in(TURUL, "bob");
    let stranger = agent(&bob, &[json!({ "review": review })]);
    assert_eq!(stranger["answers"][0]["isError"], true);
    assert!(!stranger.to_string().contains("authorization_removed"));
    lab.grant("somebody-else");
    let revoked = agent(&alice, &[json!({ "review": review })]);
    assert_eq!(revoked["answers"][0]["isError"], true);
    assert!(!revoked.to_string().contains("authorization_removed"));
}
