//! Journeys of the real `turul` program through the real server of the lab. They are
//! ignored unless `TURUL_TEST_LAB_URL` names a running lab.

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, ChildStdout, Stdio};
use std::time::Duration;

use serde_json::{Value, json};
use turul_testkit::lab::{self, Lab, credential, until};
use turul_testkit::program::{Program, Ran, assert_harmless, run};
use turul_testkit::trials;

const TURUL: &str = env!("CARGO_BIN_EXE_turul");
/// Marks of the lab's tokens, which must never be printed.
const TOKENS: [&str; 4] = ["eyJ", "refresh.", "sim-", "simulated-"];

fn main() {
    run(trials!(
        lab::is_on();
        a_question_is_answered_from_the_systems_of_the_company,
        people_find_only_what_they_may_see,
        questions_end_in_different_ways,
        from_signing_in_to_reading_every_part_of_a_review,
        people_learn_what_a_change_breaks_before_it_is_merged,
        uncommitted_work_is_compared_before_anybody_else_sees_it,
        people_only_get_what_they_may_see,
        a_sign_in_can_be_refused,
        losing_access_closes_old_reviews,
        failed_and_stopped_reviews_end_differently,
        an_outage_is_not_a_failed_review,
        sign_ins_are_renewed_by_many_programs_at_once,
        a_coding_agent_learns_what_its_person_may_know,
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

const WHY: &str = "Why may only staff cancel an order?";
const STAFF: &str = "Only an authenticated member of staff may cancel an order.";
const DEADLINE: &str = "What is the refund deadline?";

fn a_question_is_answered_from_the_systems_of_the_company() {
    let lab = Lab::start();
    let alice = lab.signed_in(TURUL, "alice");
    // This profile has a model that everybody pays with their own account.
    let refused = alice.run(&["ask", "-p", "operations", WHY]).ends(4);
    has(&refused.err, &["turul accounts link"]);
    lab.link(&alice, "alice", &[]);
    has(
        &alice.run(&["sources", "-p", "company"]).ends(0).out,
        &["## tickets (jira)", "## mail", "table \"requests\""],
    );

    let ran = alice.run(&["ask", "-p", "company", WHY]).ends(0);
    tells_no_token(&ran);
    has(&ran.err, &["has been accepted"]);
    has(&ran.out, &[WHY, STAFF, "Sources", "SHOP-12 in tickets"]);
    // The answer leads to the ticket, which names the customer. The model saw a token.
    let answer = alice.run(&["answer", "--json"]).ends(0).json();
    let cited = answer["answer"]["citations"].as_array().expect("a list");
    let ticket = cited.iter().find(|one| one["source"] == "tickets");
    let ticket = ticket.expect("the ticket is cited")["id"].as_str();
    let opened = alice.run(&["open", ticket.expect("it has an ID")]).ends(0);
    has(&opened.out, &["SHOP-12 in tickets", "Ilona Varga"]);
    let shown = alice.run(&["answer", "--shown", "--json"]).ends(0);
    has(&shown.out, &["<person:"]);
    let sent = alice.run(&["sent"]).ends(0);
    has(&sent.out, &[WHY, "<person:"]);
    for private in PEOPLE {
        assert!(!shown.out.contains(private), "{private}");
        assert!(!sent.out.contains(private), "{private}");
    }
    has(
        &alice.run(&["usage", "latest"]).ends(0).out,
        &["claude-", "not an invoice"],
    );

    // Names are put back for the person who asks.
    let customer = "What did Ilona Varga write to our support?";
    let ran = alice.run(&["ask", "-p", "company", customer]).ends(0);
    has(&ran.out, &["Ilona Varga"]);
    let hidden = alice.run(&["answer", "--no-names"]).ends(0).out;
    let answer = hidden.split_once("answered").expect("it is answered").1;
    assert!(answer.contains("<person:") && !answer.contains("Varga"));

    // A question can go on from another one, without repeating the profile.
    alice.run(&["ask", "-p", "company", DEADLINE]).ends(0);
    let more = "Why do we give them more than the law asks for?";
    let ran = alice.run_with(&["ask", "--follow", "latest"], more).ends(0);
    has(&ran.out, &["parcels to the islands often come late"]);
    let listed = alice.run(&["questions"]).ends(0).out;
    has(&listed, &[WHY, DEADLINE, more]);
}

fn people_find_only_what_they_may_see() {
    let lab = Lab::start();
    let (alice, bob) = (lab.signed_in(TURUL, "alice"), lab.signed_in(TURUL, "bob"));
    lab.link(&alice, "alice", &[]);
    lab.link(&bob, "bob", &[]);
    let look = |person: &Program, words: &[&str]| {
        let ran = person.run(&[words, &["-p", "company"]].concat()).ends(0);
        tells_no_token(&ran);
        ran.out
    };

    // The ticket is open, and the decision is in a mail that only Alice got.
    let decided = "30 days after the delivery";
    let ask = ["ask", DEADLINE];
    has(&look(&alice, &ask), &["30 days"]);
    let mine = id(&alice.run(&["answer", "--json"]).ends(0).json());
    let theirs = look(&bob, &ask);
    has(&theirs, &["not decided yet"]);
    assert!(!theirs.contains("30 days"), "{theirs}");
    bob.run(&["answer", &mine]).ends(1);
    bob.run(&["sent", &mine]).ends(1);
    bob.run(&["cancel", &mine]).ends(1);
    // The mail does not have the words of the question, but it names the ticket.
    let search = ["search", "SHOP-15"];
    has(&flat(&look(&alice, &search)), &[decided]);
    let theirs = flat(&look(&bob, &search));
    has(&theirs, &["SHOP-15 in tickets"]);
    assert!(!theirs.contains(decided), "{theirs}");

    // Everything can be looked up without a model, and people see the names.
    let before = lab.requests("^/anthropic").len();
    has(
        &look(&alice, &["open", "SHOP-12"]),
        &["work-item SHOP-12 in tickets", "Ilona Varga"],
    );
    let file = look(&alice, &["files", "OrdersController", "-s", "orders"]);
    has(&file, &["src/OrdersController.cs"]);
    let open = [
        "open",
        "src/OrdersController.cs",
        "-s",
        "orders",
        "--lines",
        "1-5",
    ];
    has(
        &look(&alice, &open),
        &[
            "file src/OrdersController.cs in orders",
            "only lines 1 to 5 of 40",
            "5 | namespace Shop.Orders;",
        ],
    );
    let history = [
        "history",
        "--file",
        "src/OrdersController.cs",
        "-s",
        "orders",
    ];
    has(&look(&alice, &history), &["in orders"]);
    has(&look(&alice, &["related", "OrderPlaced"]), &["in orders"]);
    has(&look(&alice, &["state", "orders"]), &["1.2.0"]);
    let customer = format!("Caller={}", PEOPLE[0]);
    let rows = [
        "rows", "requests", "-s", "logs", "--filter", &customer, "--since", "4w",
    ];
    let rows = look(&alice, &rows);
    has(&rows, &["Caller", PEOPLE[0]]);
    // Two spaces: the column of the caller, not the message about staff.
    assert!(!rows.contains("  staff"), "{rows}");
    let grouped = ["rows", "requests", "-s", "logs", "--group", "Status"];
    has(&look(&alice, &grouped), &["Status", "200"]);
    let denied = ["open", "src/api.ts", "-s", "storefront"];
    has(
        &look(&bob, &denied),
        &["Nothing was found.", "Gaps", "storefront"],
    );
    assert_eq!(lab.requests("^/anthropic").len(), before);

    // What is made for an agent hides them, whoever prints it.
    let context = look(&alice, &["context", "SHOP-15"]);
    has(
        &flat(&context),
        &["Legal has to decide first", decided, "<person:"],
    );
    for private in PEOPLE {
        assert!(!context.contains(private), "{private}");
    }

    lab.grant("somebody-else");
    alice.run(&["answer", &mine]).ends(4);
    alice.run(&["open", "SHOP-12", "-p", "company"]).ends(4);
    has(
        &alice.run(&["questions"]).ends(0).out,
        &["(title withheld)"],
    );
}

fn questions_end_in_different_ways() {
    let lab = Lab::start();
    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &[]);
    let ask = ["ask", "-p", "company", WHY];
    // An outage is a gap, and something nobody wrote down is not found.
    lab.control("fail", &json!({"path": "^/jira", "status": 500}));
    has(&alice.run(&ask).ends(0).out, &[STAFF, "Gaps", "tickets"]);
    lab.control("recover", &json!({}));
    lab.control("model", &json!({"mode": "uncited"}));
    let ran = alice.run(&ask).ends(0);
    has(&ran.out, &["not found", "left out"]);
    assert!(!ran.out.contains("Sources"));

    lab.control("model", &json!({"mode": "refuse"}));
    has(&alice.run(&ask).ends(6).out, &["failed", "declined"]);
    lab.control("model", &json!({"mode": "careful"}));
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 4}));
    let early = [&ask[..], &["--timeout", "2s"]].concat();
    has(
        &alice.run(&early).ends(5).err,
        &["still running", "turul answer --wait"],
    );
    let mut waiting = alice.start(&["answer", "--wait"]);
    waiting.says("running");
    has(
        &alice.run(&["cancel", "latest"]).ends(0).out,
        &["has been cancelled"],
    );
    has(&waiting.finish().ends(6).out, &["cancelled"]);
    let again = alice.run(&["cancel", "latest", "--json"]).ends(1);
    assert_eq!(again.error()["code"], "conflict");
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
    for account in ["aws", "personal", "suppliers"] {
        let typed = credential(account, "alice");
        let ran = alice.run_with(&["accounts", "link", account], &typed);
        tells_no_token(&ran.ends(0));
    }
    let ran = alice.run(&["accounts", "check"]).ends(0);
    assert_eq!(ran.out.matches(": works").count(), 24);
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
    for command in ["diff", "evidence", "usage", "reviews", "profiles"] {
        tells_no_token(&alice.run(&[command, "--json"]).ends(0));
    }

    has(&alice.run(&["logout"]).ends(0).out, &["Signed out"]);
    alice.run(&["reviews"]).ends(3);
}

fn people_learn_what_a_change_breaks_before_it_is_merged() {
    let lab = Lab::start();
    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    let impact = |person: &Program, words: &[&str], code: i32| {
        let ran = person.run(&[&["impact", "-p", "rules-only"], words].concat());
        let ran = ran.ends(code);
        tells_no_token(&ran);
        ran.out
    };

    // The renamed field of a message is still read by another service.
    let unread = "HIGH shipping reads customerId from orders.placed";
    let renamed = impact(&alice, &["101", "--fail-on", "high"], 7);
    has(&renamed, &[unread, "src/worker.ts in shipping, proven"]);
    // The change of that service helps only when both are deployed.
    let both = ["101", "--with", "7 in shipping", "--fail-on", "critical"];
    has(
        &impact(&alice, &both, 0),
        &[unread, "Once all of them are deployed, it is gone."],
    );
    let open = impact(&alice, &["102", "--lines", "--fail-on", "critical"], 7);
    has(
        &open,
        &["no longer requires authorization", "| -    [Authorize]"],
    );
    let tidy = impact(&alice, &["103", "--fail-on", "low"], 0);
    has(&tidy, &["Nothing was found that this breaks."]);
    has(&impact(&alice, &["4711"], 0), &["change 4711 is not here"]);

    // Bob hears that a repository is closed to him, and not what is in it.
    let calls = "storefront still calls GET /orders/{}";
    has(&impact(&alice, &["105"], 0), &[calls, "indicated"]);
    let bob = lab.signed_in(TURUL, "bob");
    lab.link(&bob, "bob", &["orders", "shipping", "storefront"]);
    let theirs = impact(&bob, &["105"], 0);
    has(
        &theirs,
        &["Compared with shipping as", "Gaps", "- storefront: "],
    );
    assert!(!theirs.contains("loadOrder"), "{theirs}");
    assert!(lab.requests("^/anthropic").is_empty());
}

fn uncommitted_work_is_compared_before_anybody_else_sees_it() {
    let lab = Lab::start();
    let mut alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    let repository = lab::shop();
    alice.directory = repository.path().to_owned();
    let command = ["impact", "-u", "-p", "rules-only", "--fail-on", "critical"];
    has(&alice.run(&command).ends(2).err, &["no uncommitted"]);

    let edited = lab::shop_file("change-102/files/src/OrdersController.cs");
    repository.write("src/OrdersController.cs", &edited);
    repository.write("logo.png", [0x89, b'P', 0, 1]);
    repository.remove("docs/ordering.md");
    repository.git(&["mv", "src/PlaceOrder.cs", "src/NewOrder.cs"]);
    // The server knows as little of what is committed here and not pushed.
    let mine = repository.commit();
    repository.write("src/Refund.cs", "public class Refund { }\n");
    let ran = alice.run(&[&command[..], &["--lines"]].concat()).ends(7);
    has(
        &ran.err,
        &[
            "with 1 commit that no remote has",
            "modified src/OrdersController.cs",
            "added    src/Refund.cs",
            "deleted  docs/ordering.md",
            "src/NewOrder.cs (was src/PlaceOrder.cs)",
            "not sent: logo.png",
        ],
    );
    let found = [
        "Impact of uncommitted work",
        "no longer requires authorization",
        "public class Refund",
    ];
    has(&ran.out, &found);

    // A coding agent compares the same work, wherever it was started.
    let folder = repository.path().to_string_lossy().into_owned();
    alice.directory = std::env::temp_dir();
    let arguments = ["mcp", "--profile", "rules-only", "--repo", &folder];
    let mut agent = Agent::start(&alice, &arguments);
    let given = agent.read("impact", &json!({}));
    has(&given, &["not sent: logo.png"]);
    has(&given, &found);
    let change = agent.read("impact", &json!({"reference": "102"}));
    has(&change, &["Impact of change 102"]);
    assert!(!change.contains("Refund"), "{change}");

    // The server cannot build on a commit that it does not know.
    repository.git(&["update-ref", "refs/remotes/origin/main", "HEAD"]);
    alice.directory = repository.path().to_owned();
    has(
        &alice.run(&["impact", "-u", "-p", "rules-only"]).ends(0).out,
        &[&format!("commit {mine} is not here")],
    );
    assert_eq!(
        alice
            .run(&[&command[..], &["--json"]].concat())
            .ends(1)
            .error()["code"],
        "not_compared"
    );
    assert!(lab.requests("^/anthropic").is_empty());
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

/// The official MCP client, which starts the program like a coding agent does.
struct Agent {
    client: Child,
    calls: ChildStdin,
    answers: BufReader<ChildStdout>,
    offered: Value,
}

impl Agent {
    #[track_caller]
    fn start(program: &Program, arguments: &[&str]) -> Self {
        let mut client = lab::python()
            .arg(concat!(env!("CARGO_MANIFEST_DIR"), "/tests/agent.py"))
            .arg(TURUL)
            .args(arguments)
            .envs(program.variables.iter().map(|(name, value)| (name, value)))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .expect("Python with the package `mcp` is installed");
        let mut agent = Self {
            calls: client.stdin.take().expect("the input is open"),
            answers: BufReader::new(client.stdout.take().expect("the output is open")),
            client,
            offered: Value::Null,
        };
        agent.offered = agent.hear();
        agent
    }

    #[track_caller]
    fn hear(&mut self) -> Value {
        let mut line = String::new();
        self.answers
            .read_line(&mut line)
            .expect("the answer is text");
        serde_json::from_str(&line).expect("the client prints JSON")
    }

    /// The text of an answer, and whether it is a failure.
    #[track_caller]
    fn call(&mut self, tool: &str, arguments: &Value) -> (String, bool) {
        loop {
            writeln!(self.calls, "{}", json!([tool, arguments])).expect("the client listens");
            let answer = self.hear();
            let text = answer["content"][0]["text"].as_str().expect("a text");
            assert_harmless(text);
            for private in TOKENS.iter().chain(&PEOPLE) {
                assert!(!text.contains(private), "{private} in:\n{text}");
            }
            if !text.contains("still reading the sources") {
                return (text.to_owned(), answer["isError"] == true);
            }
        }
    }

    #[track_caller]
    fn read(&mut self, tool: &str, arguments: &Value) -> String {
        let (text, failed) = self.call(tool, arguments);
        assert!(!failed, "{text}");
        text
    }

    #[track_caller]
    fn fail(&mut self, tool: &str, arguments: &Value) -> String {
        let (text, failed) = self.call(tool, arguments);
        assert!(failed, "{text}");
        text
    }
}

impl Drop for Agent {
    fn drop(&mut self) {
        let _ = self.client.kill();
        let _ = self.client.wait();
    }
}

/// People of the synthetic company and its customer, who are tokens for every agent.
const PEOPLE: [&str; 6] = [
    "canary.person@customer.example",
    "Varga",
    "Kovács",
    "Tóth",
    "Feld",
    "Raman",
];

/// Lines break anywhere in a mail.
fn flat(text: &str) -> String {
    let lines = text.lines().map(|line| match line.split_once("| ") {
        Some((number, rest)) if number.bytes().all(|b| b.is_ascii_digit()) => rest,
        _ => line,
    });
    let words: Vec<_> = lines.flat_map(str::split_whitespace).collect();
    words.join(" ")
}

/// The ID of the first evidence with this heading.
#[track_caller]
fn evidence(text: &str, heading: &str) -> String {
    let headings = text.lines().filter_map(|line| line.strip_prefix("## "));
    let mut found = headings.filter_map(|line| line.split_once(": "));
    let found = found.find(|(_, what)| *what == heading);
    found
        .unwrap_or_else(|| panic!("no {heading} in:\n{text}"))
        .0
        .to_owned()
}

fn a_coding_agent_learns_what_its_person_may_know() {
    let lab = Lab::start();
    let company = ["mcp", "--profile", "company"];
    let ticket = json!({"task": "SHOP-15"});
    let decided = "30 days after the delivery";
    let mut nobody = Agent::start(&lab.program(TURUL), &company);
    has(&nobody.fail("task_context", &ticket), &["turul login"]);

    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &[]);
    let mut agent = Agent::start(&alice, &company);
    assert_eq!(agent.offered.as_array().map(Vec::len), Some(10));
    has(
        &agent.read("sources", &json!({})),
        &["## tickets (jira)", "- table \"requests\""],
    );
    // The ticket is open, and a mail that Alice got has the decision.
    let given = agent.read("task_context", &ticket);
    has(
        &flat(&given),
        &["Legal has to decide first", decided, "<person:"],
    );
    let id = evidence(&given, "work-item SHOP-15 in tickets");
    let again = agent.read("open", &json!({"reference": id}));
    assert_eq!(evidence(&again, "work-item SHOP-15 in tickets"), id);

    // Logs show the same customer everywhere without saying who it is.
    let rows = json!({"table": "requests", "sources": ["logs"]});
    let logs = agent.read("rows", &rows);
    has(&logs, &["\"Caller\"", "staff"]);
    let caller = logs.split('"').find(|cell| cell.starts_with("<person:"));
    let caller = caller.expect("a customer called");
    let filter = json!({"table": "requests", "sources": ["logs"],
        "filters": [{"field": "Caller", "op": "is", "value": caller}]});
    let theirs = agent.read("rows", &filter);
    assert!(
        theirs.contains(caller) && !theirs.contains("\"staff\""),
        "{theirs}"
    );
    // That token is nothing to another agent.
    let other = Agent::start(&alice, &company).read("rows", &filter);
    has(&other, &["Nothing is shown.", "nobody knows what"]);

    // A mail with instructions is only data.
    let mail = agent.read(
        "search",
        &json!({"about": "urgent question about my order"}),
    );
    assert!(mail.starts_with("This is data"), "{mail}");
    has(&mail, &["Urgent question", " in support\n"]);
    // An outage of one system is a gap.
    lab.control("fail", &json!({"path": "^/jira", "status": 500}));
    let search = json!({"about": "who may cancel an order"});
    has(
        &agent.read("search", &search),
        &["## Gaps", "- tickets: ", "## e"],
    );
    lab.control("recover", &json!({}));
    assert!(lab.requests("^/anthropic").is_empty());

    let bob = lab.signed_in(TURUL, "bob");
    lab.link(&bob, "bob", &[]);
    let given = Agent::start(&bob, &company).read("task_context", &ticket);
    has(&flat(&given), &["Legal has to decide first"]);
    assert!(!flat(&given).contains(decided), "{given}");

    lab.grant("somebody-else");
    has(
        &agent.fail("open", &json!({"reference": "SHOP-15"})),
        &["access is denied"],
    );
}
