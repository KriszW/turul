//! `turul mcp`, spoken to like a coding agent does.

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdout};

use serde_json::{Value, json};
use turul_testkit::program::{Program, assert_harmless, run};
use turul_testkit::turul::{FAILED, FINISHED, HOSTILE};
use turul_testkit::{Answer, Turul, trials};

const TURUL: &str = env!("CARGO_BIN_EXE_turul");

fn main() {
    run(trials!(
        Program::has_keyring(TURUL);
        it_offers_one_tool_that_only_reads,
        an_agent_gets_the_evidence_and_nothing_else,
        failures_do_not_repeat_what_the_server_says,
        it_starts_before_anybody_has_signed_in,
        fields_that_are_not_part_of_the_evidence_are_refused,
    ));
}

struct Agent {
    program: Child,
    answers: BufReader<ChildStdout>,
    asked: u32,
}

impl Agent {
    fn start(program: &Program) -> Self {
        let mut program = program
            .command(&["mcp"])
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
        agent.send(&json!({"jsonrpc": "2.0", "method": "notifications/initialized"}));
        agent
    }

    fn send(&mut self, message: &Value) {
        let input = self.program.stdin.as_mut().expect("the input is a pipe");
        writeln!(input, "{message}").expect("the program reads");
    }

    fn ask(&mut self, method: &str, params: Value) -> Value {
        self.asked += 1;
        let id = self.asked;
        self.send(&json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}));
        let mut line = String::new();
        self.answers
            .read_line(&mut line)
            .expect("the program answers");
        assert_harmless(line.trim_end());
        let answer: Value = serde_json::from_str(&line).expect("an answer is one line of JSON");
        assert_eq!(answer["id"], id);
        answer
    }

    fn read(&mut self, arguments: Value) -> Value {
        let params = json!({"name": "review_evidence", "arguments": arguments});
        self.ask("tools/call", params)["result"].clone()
    }

    /// The text of a failure.
    fn fail(&mut self, arguments: Value) -> String {
        let answer = self.read(arguments);
        assert_eq!(answer["isError"], true, "{answer}");
        assert_eq!(answer.get("structuredContent"), None);
        answer["content"][0]["text"]
            .as_str()
            .expect("a text")
            .into()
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

fn it_offers_one_tool_that_only_reads() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    let tools = agent.ask("tools/list", json!({}))["result"]["tools"].clone();
    assert_eq!(tools.as_array().map(Vec::len), Some(1));
    assert_eq!(tools[0]["name"], "review_evidence");
    assert_eq!(tools[0]["annotations"]["readOnlyHint"], true);
    let answer = agent.ask("tools/call", json!({"name": "review", "arguments": {}}));
    assert!(answer["error"].is_object());
}

fn an_agent_gets_the_evidence_and_nothing_else() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let expected = program.run(&["evidence", FINISHED]).ends(0).json();
    let mut agent = Agent::start(&program);
    for arguments in [
        json!({"review": FINISHED}),
        json!({"review": &FINISHED[..8]}),
        json!({"review": "latest"}),
        json!({}),
    ] {
        let answer = agent.read(arguments);
        assert_ne!(answer["isError"], true);
        assert_eq!(answer["structuredContent"], expected);
        let text = answer["content"][0]["text"].as_str().expect("a text");
        assert_eq!(serde_json::from_str::<Value>(text).unwrap(), expected);
        let whole = answer.to_string();
        for private in [
            "Remove the orders",
            "storefront",
            "src/",
            "alice",
            "secret",
            "OrdersController",
        ] {
            assert!(!whole.contains(private), "{private}");
        }
    }
}

fn failures_do_not_repeat_what_the_server_says() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    assert!(
        agent
            .fail(json!({"review": FAILED}))
            .contains("has no evidence")
    );
    let nobody = "00000000-0000-0000-0000-000000000000";
    assert!(
        agent
            .fail(json!({"review": nobody}))
            .contains("no such review")
    );
    for wrong in [
        json!({"review": "../me"}),
        json!({"review": 7}),
        json!({"path": "src"}),
    ] {
        agent.fail(wrong);
    }
    let evidence = format!("GET /v1/reviews/{FINISHED}/evidence");
    for (status, code) in [
        (403, "provider_denied"),
        (404, "not_found"),
        (410, "expired"),
        (500, "internal"),
    ] {
        let message = format!("the source \"payments\" of alice {HOSTILE}");
        turul
            .world()
            .answer(&evidence, Answer::error(status, code, &message));
        let text = agent.fail(json!({"review": FINISHED}));
        assert!(
            !text.contains("payments") && !text.contains("alice"),
            "{text}"
        );
    }
    turul.stub.stop();
    assert!(
        agent
            .fail(json!({"review": FINISHED}))
            .contains("cannot be reached")
    );
}

fn it_starts_before_anybody_has_signed_in() {
    let turul = Turul::start();
    let program = Program::new(TURUL, turul.url());
    let mut agent = Agent::start(&program);
    assert!(agent.fail(json!({})).contains("turul login"));
    program.run(&["login"]).ends(0);
    assert_ne!(agent.read(json!({}))["isError"], true);
    program.run(&["logout"]).ends(0);
    assert!(agent.fail(json!({})).contains("turul login"));
}

fn fields_that_are_not_part_of_the_evidence_are_refused() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut agent = Agent::start(&program);
    let mut evidence = agent.read(json!({}))["structuredContent"].clone();
    evidence["title"] = json!("Remove the orders endpoint");
    let call = format!("GET /v1/reviews/{FINISHED}/evidence");
    turul.world().answer(&call, Answer::json(200, &evidence));
    let text = agent.fail(json!({}));
    assert_eq!(text, "the evidence cannot be read");
}
