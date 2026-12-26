//! The questions of the pretend Turul, their answers and what can be looked up.

use serde_json::{Value, json};

use crate::stub::{Answer, Request};
use crate::turul::{HOSTILE, Outcome, World};

/// The answered question that is in the history from the start.
pub const ANSWERED: &str = "9c4f3085-9d6c-4d71-a082-3eb29c2f5d43";
/// The question after it, in the same conversation.
pub const FOLLOWED: &str = "ad504196-ae7d-4e82-b193-4fc3ad306e54";
pub const UNANSWERED: &str = "be6152a7-bf8e-4f93-82a4-50d4be417f65";
pub const HIDDEN: &str = "cf7263b8-c09f-40a4-93b5-61e5cf528076";

/// What the pretend Turul suggests to ask. The second one is hostile.
pub const EXAMPLES: [&str; 2] = [
    "Why may only staff cancel an order?",
    "What does \u{202e}evil\u{202c} mean?",
];

const NOTHING: &str = "there is no such thing here, or it is not visible to you";

pub(crate) fn api(world: &mut World, request: &Request, parts: &[&str]) -> Answer {
    match (request.method.as_str(), parts) {
        ("GET", ["v1", "profiles", _, "sources"]) => Answer::json(200, &sources()),
        ("POST", ["v1", "lookups"]) => Answer::json(200, &found(&request.json()["lookup"])),
        ("POST", ["v1", "agents", "context"]) => {
            let [ticket, document, rows] = told();
            hand(world, request, &[ticket, document], &[rows])
        }
        ("POST", ["v1", "agents", "lookups"]) => {
            let found = told_about(&request.json()["lookup"]);
            hand(world, request, &found, &[])
        }
        ("GET", ["v1", "agents", "sources"]) => Answer::json(200, &sources()),
        ("POST", ["v1", "questions"]) => {
            let request = request.json();
            let mut known = world.questions.iter();
            if known.any(|one| one["id"] == request["follows"] && one["finished_at"].is_null()) {
                let why = "the question before this one has no answer yet";
                return Answer::error(409, "not_answered", why);
            }
            let question = asked(&request, &world.questions);
            world.questions.insert(0, question.clone());
            Answer::json(202, &question)
        }
        ("GET", ["v1", "questions"]) => {
            let conversation = request.field("conversation");
            let questions = world.questions.iter().filter(|question| {
                conversation.is_none()
                    || question["conversation"].as_str() == conversation.as_deref()
            });
            page(request, questions)
        }
        (_, ["v1", "questions", id, rest @ ..]) => {
            let outcome = world.outcome;
            let mut questions = world.questions.iter_mut();
            questions
                .find(|question| question["id"] == **id)
                .and_then(|question| about(request, rest, question, outcome))
                .unwrap_or_else(|| Answer::error(404, "not_found", "there is no such question"))
        }
        _ => Answer::error(404, "not_found", "there is no such address"),
    }
}

/// The part of the list that was asked for, without what only one question has.
fn page<'a>(request: &Request, all: impl Iterator<Item = &'a Value>) -> Answer {
    let number = |field: &str| request.field(field).and_then(|text| text.parse().ok());
    let (limit, start) = (number("limit").unwrap_or(20), number("before").unwrap_or(0));
    let mut rest: Vec<_> = all.skip(start).cloned().collect();
    let more = rest.len() > limit;
    rest.truncate(limit);
    let details = [
        "request",
        "workspace_revision",
        "progress",
        "looked_up",
        "answer",
    ];
    for question in &mut rest {
        let fields = question.as_object_mut().expect("a question is an object");
        fields.retain(|field, _| !details.contains(&&**field));
    }
    let next = more.then(|| (start + limit).to_string());
    Answer::json(200, &json!({"questions": rest, "next": next}))
}

fn about(
    request: &Request,
    rest: &[&str],
    question: &mut Value,
    outcome: Outcome,
) -> Option<Answer> {
    let finished = question["finished_at"].is_string();
    Some(match (request.method.as_str(), rest) {
        ("GET", []) => {
            advance(question, outcome);
            Answer::json(200, question)
        }
        ("POST", ["cancel"]) if finished => {
            Answer::error(409, "conflict", "the question has already finished")
        }
        ("POST", ["cancel"]) => {
            end(question, "cancelled");
            Answer::text(204, "")
        }
        ("GET", _) if question["answer"].is_null() => {
            Answer::error(409, "no_result", "this question has no result to look at")
        }
        ("GET", ["evidence", evidence]) => {
            let shown = shown();
            let item = shown.iter().find(|item| item["id"] == **evidence)?;
            Answer::json(200, &found(&item["open"]))
        }
        ("GET", ["names"]) => Answer::json(
            200,
            &json!({"names": {"<person:1>": format!("Ilona Varga {HOSTILE}"),
                "<email:1>": "ilona@customer.example"},
                "gaps": ["builds: the build server did not answer"]}),
        ),
        ("GET", ["shown"]) => Answer::json(
            200,
            &json!({"shown": shown(), "expires_at": "2026-04-04T05:06:07Z"}),
        ),
        ("GET", ["sent", step @ ("1" | "2")]) => Answer::json(
            200,
            &json!({"step": step.parse::<u64>().ok(), "steps": 2,
                "text": format!("Question\nWho may cancel an order?\n{HOSTILE}"),
                "expires_at": "2026-04-04T05:06:07Z"}),
        ),
        _ => return None,
    })
}

/// What a coding agent gets. The first time, the server remembers nothing of it.
fn hand(world: &mut World, request: &Request, evidence: &[Value], left_out: &[Value]) -> Answer {
    let session = request.json()["session"].to_string();
    let fresh = world.agents.insert(session);
    let gaps = match evidence {
        [] => json!([NOTHING]),
        _ => json!([]),
    };
    let left_out: Vec<_> = left_out.iter().map(cited).collect();
    let omitted = left_out.len() * 2;
    Answer::json(
        200,
        &json!({"evidence": evidence, "left_out": left_out, "omitted": omitted, "gaps": gaps,
            "more": evidence.len() == 2, "fresh": fresh}),
    )
}

/// What was looked up. The last step is not done while the question is running.
fn looked_up(done: bool) -> Value {
    let found = if done { json!(["e3"]) } else { json!([]) };
    json!([
        {"step": 1, "tool": "search", "about": format!("order cancel {HOSTILE}"), "done": true,
         "found": ["e1", "e2"], "more": true, "gaps": []},
        {"step": 1, "tool": "state", "about": "", "done": true, "found": [], "more": false,
         "gaps": ["builds: the build server did not answer"]},
        {"step": 2, "tool": "rows", "about": "requests", "done": done, "found": found,
         "more": false, "gaps": []},
    ])
}

fn end(question: &mut Value, state: &str) {
    question["state"] = json!(state);
    question["progress"] = json!("");
    question["finished_at"] = json!("2026-03-04T05:07:00Z");
}

/// Moves a question one state further each time somebody looks.
fn advance(question: &mut Value, outcome: Outcome) {
    match (question["state"].as_str(), outcome) {
        (Some("queued"), _) => {
            question["state"] = json!("running");
            question["progress"] = json!(format!("search: order cancel {HOSTILE}"));
            question["looked_up"] = looked_up(false);
        }
        (Some("running"), Outcome::Failure) => {
            end(question, "failed");
            question["failure"] = json!("the model service failed");
        }
        (Some("running"), Outcome::Unknown) => {
            end(question, "completed");
            question["statements"] = json!(0);
            question["answer"] = nothing();
        }
        (Some("running"), Outcome::Answered) => {
            end(question, "completed");
            question["statements"] = json!(3);
            question["looked_up"] = looked_up(true);
            question["answer"] = answer();
        }
        _ => {}
    }
}

// --- what is in it ---------------------------------------------------------------------

pub(crate) fn history() -> Vec<Value> {
    let mut follow_up = question(FOLLOWED, ANSWERED, "And who decided that?");
    end(&mut follow_up, "completed");
    follow_up["request"]["follows"] = json!(ANSWERED);
    follow_up["statements"] = json!(0);
    follow_up["answer"] = nothing();
    let mut answered = question(ANSWERED, ANSWERED, "Who may cancel an order?");
    end(&mut answered, "completed");
    answered["statements"] = json!(3);
    answered["looked_up"] = looked_up(true);
    answered["answer"] = answer();
    let title = format!("Hostile {HOSTILE} question");
    let mut unanswered = question(UNANSWERED, UNANSWERED, &title);
    end(&mut unanswered, "failed");
    unanswered["failure"] = json!(format!("the model declined to answer {HOSTILE}"));
    let mut hidden = question(HIDDEN, HIDDEN, "");
    end(&mut hidden, "completed");
    hidden["withheld"] = json!(true);
    vec![follow_up, answered, unanswered, hidden]
}

/// A conversation of so many answered questions, the newest first.
pub fn long(count: usize) -> Vec<Value> {
    let id = |number: usize| format!("{number:08x}-0000-4000-8000-000000000000");
    let turn = |number: usize| {
        let mut turn = question(&id(number), &id(1), &format!("Why {number}?"));
        if number > 1 {
            turn["request"]["follows"] = json!(id(number - 1));
        }
        end(&mut turn, "completed");
        turn["statements"] = json!(3);
        turn["looked_up"] = looked_up(true);
        turn["answer"] = answer();
        turn
    };
    (1..=count).rev().map(turn).collect()
}

fn question(id: &str, conversation: &str, text: &str) -> Value {
    json!({
        "id": id, "conversation": conversation, "profile": "backend", "title": text,
        "state": "queued", "created_at": "2026-03-04T05:06:07Z", "finished_at": null,
        "failure": null, "statements": null, "withheld": false,
        "request": {"profile": "backend", "question": text, "follows": null, "lookups": []},
        "workspace_revision": "r1", "progress": "", "looked_up": [], "answer": null,
    })
}

fn asked(request: &Value, known: &[Value]) -> Value {
    let id = format!("{:08x}-0000-4000-9000-000000000000", known.len());
    let earlier = known.iter().find(|one| one["id"] == request["follows"]);
    let conversation = earlier.map_or(json!(id), |one| one["conversation"].clone());
    let mut question = question(&id, "", request["question"].as_str().unwrap_or_default());
    question["conversation"] = conversation;
    question["profile"] = request["profile"].clone();
    question["request"] = request.clone();
    question
}

fn answer() -> Value {
    json!({
        "statements": [
            {"text": "Only staff may cancel an order.", "evidence": ["e1", "e2"]},
            {"text": "<person:1> reported that a stranger cancelled hers.", "evidence": ["e1"]},
            {"text": format!("Hostile {HOSTILE} statement"), "evidence": ["e3"]},
        ],
        "missing": "Nothing says since when.",
        "citations": [
            {"id": "e1", "kind": "work-item", "source": "tickets", "title": "A stranger cancelled",
             "place": "SHOP-12", "at": "2026-03-01T08:00:00Z"},
            {"id": "e2", "kind": "file", "source": "orders", "title": "docs/cancel.md",
             "place": "docs/cancel.md:3-9", "at": null},
            {"id": "e3", "kind": "rows", "source": "logs", "title": format!("requests {HOSTILE}"),
             "place": "requests", "at": null},
        ],
        "gaps": ["builds: the build server did not answer"],
        "dropped": 1, "steps": 2, "shown": 3, "model": "model-1", "usage_complete": true,
        "asked": "Who may cancel an order?",
    })
}

/// An answer that says only what is not known.
fn nothing() -> Value {
    json!({
        "statements": [], "missing": "No source says who decided it.", "citations": [],
        "gaps": [], "dropped": 0, "steps": 1, "shown": 0, "model": "model-1",
        "usage_complete": true, "asked": "And who decided that?",
    })
}

fn ticket() -> Value {
    json!({"tool": "open", "reference": "SHOP-12", "sources": ["tickets"]})
}

fn document() -> Value {
    json!({"tool": "open", "reference": "docs/cancel.md", "sources": ["orders"], "first": 3,
        "last": 9})
}

fn logs() -> Value {
    json!({"tool": "rows", "sources": ["logs"], "table": "requests",
        "filters": [{"field": "Status", "op": "is", "value": "500"}]})
}

fn shown() -> [Value; 3] {
    [
        json!({"id": "e1", "kind": "work-item", "source": "tickets", "title": "A stranger cancelled",
            "place": "SHOP-12", "at": "2026-03-01T08:00:00Z", "step": 1,
            "text": "<person:1> writes from <email:1>.", "first": 1, "last": 1, "total": 1,
            "cut": false, "details": [{"name": "state", "value": "Done"}], "open": ticket()}),
        json!({"id": "e2", "kind": "file", "source": "orders", "title": "docs/cancel.md",
            "place": "docs/cancel.md:3-9", "at": null, "step": 1,
            "text": "Only staff may cancel.", "first": 3, "last": 9, "total": 40, "cut": true,
            "open": document()}),
        json!({"id": "e3", "kind": "rows", "source": "logs", "title": format!("requests {HOSTILE}"),
            "place": "requests", "at": null, "step": 2, "columns": ["Caller", "Status"],
            "rows": [["<person:1>", 500], [null, 500]], "open": logs()}),
    ]
}

/// The same things as an agent gets them.
fn told() -> [Value; 3] {
    shown().map(|mut item| {
        item.as_object_mut().map(|fields| fields.remove("open"));
        item
    })
}

fn cited(item: &Value) -> Value {
    let fields = ["id", "kind", "source", "title", "place", "at"];
    let fields = fields.map(|field| (field.to_owned(), item[field].clone()));
    Value::Object(fields.into_iter().collect())
}

fn told_about(lookup: &Value) -> Vec<Value> {
    let [ticket, document, rows] = told();
    match (lookup["tool"].as_str(), lookup["reference"].as_str()) {
        (Some("search"), _) => vec![ticket, document],
        (Some("open"), Some("SHOP-12" | "e1")) => vec![ticket],
        (Some("open"), Some("docs/cancel.md" | "e2")) => vec![document],
        (Some("rows"), _) => vec![rows],
        (Some("impact"), Some(change)) => compared(change, "<person:1>")
            .into_iter()
            .zip(["e4", "e5", "e6"])
            .map(|(mut item, id)| {
                item["id"] = json!(id);
                item["step"] = json!(1);
                let details = item["details"].as_object().into_iter().flatten();
                item["details"] = details
                    .map(|(name, value)| json!({"name": name, "value": value}))
                    .collect();
                item.as_object_mut().map(|fields| fields.remove("open"));
                item
            })
            .collect(),
        _ => vec![],
    }
}

/// What a change breaks: change 103 nothing, change 404 is not there, and everything else
/// breaks a consumer.
fn compared(change: &str, author: &str) -> Vec<Value> {
    if change.contains("404") {
        return vec![];
    }
    let breaks = !change.contains("103");
    let again = json!({"tool": "impact", "reference": change});
    let file = |source: &str, path: &str| {
        json!({"tool": "open", "reference": path,
        "sources": [source]})
    };
    let mut items = vec![json!({
        "kind": "comparison", "source": "orders", "title": format!("Impact of {change}"),
        "place": change, "text": format!("{author} changed it. {HOSTILE}"),
        "details": {"files": 1, "changes": 1, "proven": u8::from(breaks), "indicated": 0},
        "columns": ["what", "happened", "place", "used by"],
        "rows": [["field orderId", "removed", "orders/src/Events.cs:4", "handle in shipping"]],
        "open": again,
    })];
    if breaks {
        items.push(json!({
            "kind": "impact", "source": "shipping", "place": "src/worker.ts",
            "title": "shipping expects the field orderId, which is gone",
            "text": "src/worker.ts:7 handle (shipping): expects this field\n    message.orderId",
            "details": {"rule": "message_field_missing", "category": "contract",
                "severity": "high", "certainty": "proven"},
            "open": file("shipping", "src/worker.ts"),
        }));
    }
    items.push(json!({
        "kind": "diff", "source": "orders", "place": "src/Events.cs",
        "title": "src/Events.cs changed", "text": "-  string OrderId", "details": {"change": "changed"},
        "open": file("orders", "src/Events.cs"),
    }));
    items
}

/// What a lookup finds, before the tokenizer. Only a few things are there.
fn found(lookup: &Value) -> Value {
    let ticket = json!({"kind": "work-item", "source": "tickets", "title": "A stranger cancelled",
        "place": "SHOP-12", "text": format!("Ilona Varga writes. {HOSTILE}"), "first": 1,
        "last": 1, "total": 1, "details": {"state": "Done", "points": 3},
        "at": "2026-03-01T08:00:00Z", "url": "https://tickets.example/SHOP-12",
        "open": ticket()});
    let document = json!({"kind": "file", "source": "orders", "title": "docs/cancel.md",
        "place": "docs/cancel.md:3-9", "text": "Only staff may cancel.", "first": 3, "last": 9,
        "total": 40, "cut": true, "open": document()});
    let rows = json!({"kind": "rows", "source": "logs", "title": "requests", "place": "requests",
        "columns": ["Caller", "Status"], "rows": [["Ilona Varga", 500], [null, 500]],
        "total": 2, "open": logs()});
    let items = match (lookup["tool"].as_str(), lookup["reference"].as_str()) {
        (Some("search"), _) => vec![ticket, document],
        (Some("open"), Some("SHOP-12")) => vec![ticket],
        (Some("open"), Some("docs/cancel.md")) => vec![document],
        (Some("rows"), _) => vec![rows],
        (Some("impact"), Some(change)) => compared(change, "Ilona Varga"),
        _ => vec![],
    };
    let gaps = match items.len() {
        0 => json!([NOTHING]),
        _ => json!([]),
    };
    json!({"items": items, "gaps": gaps, "cut": false})
}

fn sources() -> Value {
    json!({
        "sources": [
            {"name": "orders", "kind": "github", "description": "The order service",
             "tools": ["search", "files", "open", "related", "impact", "history"], "tables": []},
            {"name": "tickets", "kind": "jira", "description": format!("Tickets {HOSTILE}"),
             "tools": ["search", "open"], "tables": []},
            {"name": "logs", "kind": "kusto", "description": "Requests of all services",
             "tools": ["rows"],
             "tables": [{"name": "requests", "title": "Requests", "fields": ["Caller", "Status"],
                 "timed": true}]},
        ],
        "gaps": ["builds: the build server did not answer"],
    })
}
