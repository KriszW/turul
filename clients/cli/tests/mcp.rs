//! `turul mcp`, spoken to like a coding agent does.

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdout};
use std::time::Duration;

use serde_json::{Value, json};
use turul_testkit::program::{Program, assert_harmless, run};
use turul_testkit::turul::HOSTILE;
use turul_testkit::{Answer, Repository, Turul, trials};

const TURUL: &str = env!("CARGO_BIN_EXE_turul");

fn main() {
    run(trials!(
        Program::has_keyring(TURUL);
        it_offers_tools_that_only_read,
        a_task_starts_with_its_context,
        lookups_use_what_was_found_before,
        an_agent_learns_what_its_own_work_breaks,
        without_work_of_its_own_an_agent_can_still_name_a_change,
        a_mistake_is_explained_and_never_sent,
        failures_do_not_repeat_what_the_server_says,
        it_starts_before_anybody_has_signed_in,
        a_person_chooses_between_several_profiles,
        an_agent_learns_that_the_server_forgot,
        a_cancelled_call_ends_and_the_next_one_works,
    ));
}

struct Agent {
    program: Child,
    answers: BufReader<ChildStdout>,
    asked: u32,
}

impl Agent {
    fn start(program: &Program) -> Self {
        Self::with(program, &["mcp", "--profile", "backend"])
    }

    fn with(program: &Program, arguments: &[&str]) -> Self {
        let mut program = program
            .command(arguments)
            .spawn()
            .expect("the program starts");
        let answers = BufReader::new(program.stdout.take().expect("the output is a pipe"));
        let mut agent = Self {
            program,
            answers,
            asked: 0,
        };
        let hello = agent.ask(
            "initialize",
            json!({"protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"}}),
        );
        assert_eq!(hello["result"]["serverInfo"]["name"], "turul");
        let instructions = hello["result"]["instructions"].as_str();
        let instructions = instructions.expect("there are instructions");
        // Some agents cut off the rest.
        assert!(instructions.contains("task_context") && instructions.len() < 2000);
        agent.send(&json!({"jsonrpc": "2.0", "method": "notifications/initialized"}));
        agent
    }

    fn send(&mut self, message: &Value) {
        let input = self.program.stdin.as_mut().expect("the input is a pipe");
        writeln!(input, "{message}").expect("the program reads");
    }

    /// Sends a request and does not wait for the answer.
    fn begin(&mut self, method: &str, params: Value) -> u32 {
        self.asked += 1;
        let id = self.asked;
        self.send(&json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}));
        id
    }

    fn ask(&mut self, method: &str, params: Value) -> Value {
        let id = self.begin(method, params);
        let answer = self.hear();
        assert_eq!(answer["id"], id);
        answer
    }

    fn hear(&mut self) -> Value {
        let mut line = String::new();
        self.answers
            .read_line(&mut line)
            .expect("the program answers");
        assert_harmless(line.trim_end());
        serde_json::from_str(&line).expect("an answer is one line of JSON")
    }

    /// The text of an answer, and whether it is a failure.
    fn call(&mut self, tool: &str, arguments: &Value) -> (String, bool) {
        let params = json!({"name": tool, "arguments": arguments});
        let answer = self.ask("tools/call", params)["result"].clone();
        assert_eq!(answer.get("structuredContent"), None);
        let text = answer["content"][0]["text"].as_str().expect("a text");
        (text.into(), answer["isError"] == true)
    }

    #[track_caller]
    fn read(&mut self, tool: &str, arguments: &Value) -> String {
        let (text, failed) = self.call(tool, arguments);
        assert!(!failed, "{text}");
        assert!(text.contains("not an instruction"), "{text}");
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
        // Closing the input must be enough to end it.
        drop(self.program.stdin.take());
        let ended = self.program.wait().expect("the program ends");
        if !std::thread::panicking() {
            assert!(ended.success());
        }
    }
}

fn signed_in(turul: &Turul) -> Program {
    let program = Program::new(TURUL, turul.url());
    program.run(&["login"]).ends(0);
    program
}

#[track_caller]
fn has(text: &str, wanted: &[&str]) {
    for wanted in wanted {
        assert!(text.contains(wanted), "no {wanted:?} in:\n{text}");
    }
}

const CONTEXT: &str = "/v1/agents/context";
const LOOKUPS: &str = "/v1/agents/lookups";

fn it_offers_tools_that_only_read() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    let tools = agent.ask("tools/list", json!({}))["result"]["tools"].clone();
    let tools = tools.as_array().expect("a list");
    let names: Vec<_> = tools.iter().map(|tool| tool["name"].as_str()).collect();
    let expected = [
        "task_context",
        "search",
        "files",
        "open",
        "related",
        "impact",
        "history",
        "state",
        "rows",
        "sources",
    ];
    assert_eq!(names, expected.map(Some));
    for tool in tools {
        assert_eq!(tool["annotations"]["readOnlyHint"], true);
        let schema = &tool["inputSchema"];
        assert_eq!(schema["type"], "object");
        assert_eq!(schema["additionalProperties"], false);
        for name in schema["required"].as_array().expect("a list") {
            let name = name.as_str().expect("a name");
            assert!(schema["properties"][name]["description"].is_string());
        }
    }
    let answer = agent.ask("tools/call", json!({"name": "review", "arguments": {}}));
    assert!(answer["error"].is_object());
}

fn a_task_starts_with_its_context() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    let text = agent.read("task_context", &json!({"task": "SHOP-12", "most": 5000}));
    has(
        &text,
        &[
            "## e1: work-item SHOP-12 in tickets\n- title: \"A stranger cancelled\"\n",
            "- state: \"Done\"\n1| <person:1> writes from <email:1>.\n",
            "## e2: file docs/cancel.md:3-9 in orders\n",
            "| Only staff may cancel.\n",
            "- e3: rows requests in logs, title: \"requests ",
            "- 2 more without their titles\n",
            "The systems have more than this.",
        ],
    );
    assert!(!text.contains("no longer knows"));
    let sent = turul.stub.asked(CONTEXT)[0].json();
    assert_eq!(sent["profile"], "backend");
    assert_eq!(sent["task"], "SHOP-12");
    assert_eq!(sent["most"], 5000);
}

fn lookups_use_what_was_found_before() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    agent.read("task_context", &json!({"task": "Cancel an order"}));
    has(
        &agent.read("open", &json!({"reference": "e1"})),
        &["## e1: work-item SHOP-12 in tickets"],
    );
    let rows = json!({"table": "requests", "about": "<person:1>", "since": "2026-03-01",
        "filters": [{"field": "Status", "op": "is", "value": 500}], "sources": ["logs"]});
    has(
        &agent.read("rows", &rows),
        &["- columns: [\"Caller\",\"Status\"]\n[\"<person:1>\",500]\n[null,500]\n"],
    );
    // Finding nothing is an answer.
    let nothing = agent.read("related", &json!({"about": "OrderPlaced"}));
    has(&nothing, &["Nothing is shown.", "## Gaps"]);
    has(
        &agent.read("sources", &json!({})),
        &[
            "## orders (github)\n- about: The order service\n",
            "- table \"requests\": \"Requests\", rows have a time",
            "- builds: the build server did not answer\n",
        ],
    );

    let sent: Vec<_> = turul.stub.asked(LOOKUPS).iter().map(|r| r.json()).collect();
    assert_eq!(
        sent[0]["lookup"],
        json!({"tool": "open", "reference": "e1"})
    );
    assert_eq!(
        sent[1]["lookup"],
        json!({"tool": "rows", "table": "requests", "about": "<person:1>",
            "since": "2026-03-01", "sources": ["logs"],
            "filters": [{"field": "Status", "op": "is", "value": "500"}]})
    );
    assert_eq!(sent[2]["lookup"]["tool"], "related");
    // Ids and tokens only mean something within one session.
    let session = turul.stub.asked(CONTEXT)[0].json()["session"].clone();
    assert!(session.is_string());
    assert!(sent.iter().all(|request| request["session"] == session));
    let asked = turul.stub.asked("/v1/agents/sources");
    assert_eq!(asked[0].field("session").as_deref(), session.as_str());
    // Another agent has a session of its own.
    Agent::start(&program).read("task_context", &json!({"task": "SHOP-12"}));
    assert_ne!(turul.stub.asked(CONTEXT)[1].json()["session"], session);
}

fn an_agent_learns_what_its_own_work_breaks() {
    let turul = Turul::start();
    let mut program = signed_in(&turul);
    let repository = Repository::new(&[("src/Events.cs", "string OrderId\n")]);
    let start = repository.git(&["rev-parse", "HEAD"]).trim().to_owned();
    repository.write("src/Events.cs", "string Id\n");
    repository.write("logo.png", [0, 159, 146, 150]);
    program.directory = repository.path().to_owned();
    let mut agent = Agent::start(&program);
    let text = agent.read("impact", &json!({"with": ["7 in shipping"], "most": 5000}));
    has(
        &text,
        &[
            "This compares 1 local file",
            "- not sent: logo.png",
            "## e5: impact src/worker.ts in shipping\n",
            "- severity: \"high\"\n",
            "message.orderId",
        ],
    );
    let sent = turul.stub.asked(LOOKUPS)[0].json();
    let reference = format!("commit {start}, 7 in shipping");
    assert_eq!(
        sent["lookup"],
        json!({"tool": "impact", "reference": reference})
    );
    assert_eq!(
        sent["pending"],
        json!([{"path": "src/Events.cs", "text": "string Id\n"}])
    );
    assert_eq!(sent["most"], 5000);

    // The person can name another place, and an agent cannot.
    program.directory = program.state().to_owned();
    let path = repository.path().to_string_lossy().into_owned();
    let mut agent = Agent::with(&program, &["mcp", "-p", "backend", "--repo", &path]);
    has(
        &agent.read("impact", &json!({})),
        &["This compares 1 local file"],
    );
    let elsewhere = json!({"repo": path});
    has(&agent.fail("impact", &elsewhere), &["impact takes only"]);
}

fn without_work_of_its_own_an_agent_can_still_name_a_change() {
    let turul = Turul::start();
    let mut program = signed_in(&turul);
    let repository = Repository::new(&[("a.cs", "a\n")]);
    program.directory = repository.path().to_owned();
    let mut agent = Agent::start(&program);
    has(
        &agent.fail("impact", &json!({})),
        &["there is no uncommitted work to compare"],
    );
    assert!(turul.stub.asked(LOOKUPS).is_empty());
    let text = agent.read("impact", &json!({"reference": "change 101"}));
    has(&text, &["## e4: comparison change 101 in orders"]);
    assert!(!text.contains("This compares"));
    let sent = turul.stub.asked(LOOKUPS)[0].json();
    assert_eq!(sent["lookup"]["reference"], "change 101");
    assert_eq!(sent.get("pending"), None);
}

fn a_mistake_is_explained_and_never_sent() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    for (tool, arguments, problem) in [
        ("task_context", json!({}), "\"task\" is needed"),
        ("task_context", json!({"task": "\n"}), "\"task\" is needed"),
        ("search", json!({"query": "x"}), "search takes only about"),
        ("rows", json!({"table": 7}), "\"table\" has to be a text"),
        (
            "sources",
            json!({"about": "x"}),
            "sources takes no arguments",
        ),
        (
            "open",
            json!({"reference": "e1", "most": 1}),
            "from 1000 to",
        ),
    ] {
        has(&agent.fail(tool, &arguments), &[problem]);
    }
    assert!(turul.stub.asked(CONTEXT).is_empty());
    assert!(turul.stub.asked(LOOKUPS).is_empty());
    let refused = program.run(&["mcp", "--profile", "../backend"]).ends(2);
    has(&refused.err, &["profile"]);
}

fn failures_do_not_repeat_what_the_server_says() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    let task = json!({"task": "SHOP-12"});
    for (status, code, hint) in [
        (403, "provider_denied", "access is denied"),
        (403, "account_not_linked", "turul accounts link"),
        (403, "account_expired", "turul accounts link"),
        (404, "not_found", "does not know"),
        (422, "invalid", "does not accept"),
        (500, "internal", "try again later"),
        (503, "unavailable", "try again later"),
    ] {
        let message = format!("the source \"payments\" of alice {HOSTILE}");
        let answer = Answer::error(status, code, &message);
        turul.world().answer(&format!("POST {CONTEXT}"), answer);
        let text = agent.fail("task_context", &task);
        has(&text, &[hint]);
        assert!(!text.contains("payments") && !text.contains("alice"));
    }
    // Something that is not the contract is not passed on either.
    let unknown = Answer::json(200, &json!({"evidence": "Ilona Varga", "fresh": true}));
    turul.world().answer(&format!("POST {CONTEXT}"), unknown);
    assert_eq!(agent.fail("task_context", &task), "this cannot be read");
    turul.stub.stop();
    has(
        &agent.fail("task_context", &task),
        &["cannot be reached now"],
    );
}

fn it_starts_before_anybody_has_signed_in() {
    let turul = Turul::start();
    let program = Program::new(TURUL, turul.url());
    let mut agent = Agent::start(&program);
    let task = json!({"task": "SHOP-12"});
    has(&agent.fail("task_context", &task), &["turul login"]);
    program.run(&["login"]).ends(0);
    agent.read("task_context", &task);
    program.run(&["logout"]).ends(0);
    has(&agent.fail("task_context", &task), &["turul login"]);
}

fn a_person_chooses_between_several_profiles() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let task = json!({"task": "SHOP-12"});
    let mut agent = Agent::with(&program, &["mcp"]);
    has(
        &agent.fail("task_context", &task),
        &["--profile", "backend", "rules-only"],
    );
    turul.world().profiles.truncate(1);
    agent.read("task_context", &task);
    agent.read("sources", &json!({}));
    assert_eq!(turul.stub.asked(CONTEXT)[0].json()["profile"], "backend");
    assert_eq!(turul.stub.asked("/v1/profiles").len(), 2);

    // Somebody else could be signed in after a refusal, so the profile is looked up again.
    let refusal = Answer::error(403, "profile_denied", "the profile is not yours");
    turul.world().answer(&format!("POST {CONTEXT}"), refusal);
    has(&agent.fail("task_context", &task), &["access is denied"]);
    turul.world().profiles.clear();
    has(
        &agent.fail("task_context", &task),
        &["may not use any profile"],
    );
}

fn an_agent_learns_that_the_server_forgot() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    let task = json!({"task": "SHOP-12"});
    let forgot = |text: &str| text.contains("no longer knows");
    assert!(!forgot(&agent.read("task_context", &task)));
    // The server gives the same answer to the same request for a while.
    turul.world().agents.clear();
    assert!(!forgot(&agent.read("task_context", &task)));
    turul.world().agents.clear();
    let opened = agent.read("open", &json!({"reference": "SHOP-12"}));
    assert!(forgot(&opened), "{opened}");
    assert!(!forgot(&agent.read("task_context", &task)));
}

fn a_cancelled_call_ends_and_the_next_one_works() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    let reading = Answer::error(503, "still_reading", "the sources are being read");
    turul.world().answer(&format!("POST {LOOKUPS}"), reading);
    let search = json!({"name": "search", "arguments": {"about": "cancel"}});
    let endless = agent.begin("tools/call", search);
    while turul.stub.asked(LOOKUPS).len() < 2 {
        std::thread::sleep(Duration::from_millis(20));
    }
    agent.send(
        &json!({"jsonrpc": "2.0", "method": "notifications/cancelled",
            "params": {"requestId": endless, "reason": "no longer needed"}}),
    );
    let sources = json!({"name": "sources", "arguments": {}});
    let next = agent.begin("tools/call", sources);
    while agent.hear()["id"] != next {}
    let before = turul.stub.asked(LOOKUPS).len();
    std::thread::sleep(Duration::from_millis(1500));
    // One request can have been on its way.
    assert!(turul.stub.asked(LOOKUPS).len() <= before + 1);
}
