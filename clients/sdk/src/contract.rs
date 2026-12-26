//! Keeps the types of this crate equal to `clients/openapi.json`.
//!
//! Every component is turned into example documents. The types have to read each of them
//! and write the same document again, and have to refuse what the contract does not allow.

use std::collections::BTreeSet;
use std::sync::LazyLock;

use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Map, Value, json};

use crate::models::*;
use crate::requests::*;
use crate::text::Secret;

static CONTRACT: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../openapi.json")).expect("openapi.json is JSON")
});

pub(crate) fn contract() -> &'static Value {
    &CONTRACT
}

fn component(name: &str) -> &'static Value {
    &contract()["components"]["schemas"][name]
}

fn resolve(schema: &Value) -> &Value {
    match schema.get("$ref").and_then(Value::as_str) {
        Some(reference) => component(reference.rsplit('/').next().unwrap()),
        None => schema,
    }
}

fn alternatives(schema: &Value) -> Option<&Vec<Value>> {
    ["anyOf", "oneOf"]
        .iter()
        .find_map(|word| schema.get(word)?.as_array())
}

fn required(schema: &Value) -> BTreeSet<&str> {
    let names = schema.get("required").and_then(Value::as_array);
    names
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect()
}

/// What the values of a map look like.
fn map_values(schema: &Value) -> &Value {
    let by_name = schema.get("patternProperties").and_then(Value::as_object);
    match schema.get("additionalProperties") {
        Some(values) if values.is_object() => values,
        _ => by_name
            .and_then(|all| all.values().next())
            .expect("a map says what its values are"),
    }
}

fn kind(schema: &Value) -> &str {
    schema["type"].as_str().unwrap_or_default()
}

// --- examples ----------------------------------------------------------------------------

/// One document for every way the schema can be met.
fn examples(schema: &Value) -> Vec<Value> {
    let schema = resolve(schema);
    if let Some(choices) = alternatives(schema) {
        return choices.iter().flat_map(examples).collect();
    }
    if let Some(value) = schema.get("const") {
        return vec![value.clone()];
    }
    if let Some(values) = schema.get("enum").and_then(Value::as_array) {
        return values.clone();
    }
    match kind(schema) {
        "null" => vec![Value::Null],
        "boolean" => vec![json!(true), json!(false)],
        "integer" => vec![json!(7)],
        "number" => vec![json!(1.5)],
        "string" => vec![match schema.get("format").and_then(Value::as_str) {
            Some("uuid") => json!("6f1c0d52-6a39-4a4e-9d5f-0b8f6f9c2a10"),
            Some("date-time") => json!("2026-03-04T05:06:07.25Z"),
            _ => {
                let fits = |text: &&&str| {
                    let rule = schema.get("pattern").and_then(Value::as_str);
                    rule.is_none_or(|rule| pattern(rule)(text))
                };
                json!(["text", "e1", "f1", "n1", "s1"].iter().find(fits).unwrap())
            }
        }],
        "array" => {
            let empty = schema.get("minItems").is_none().then(|| json!([]));
            let all = Value::Array(examples(&schema["items"]));
            [all].into_iter().chain(empty).collect()
        }
        "object" if schema.get("properties").is_some() => objects(schema),
        "object" => {
            let entries = examples(map_values(schema)).into_iter().enumerate();
            vec![
                entries
                    .map(|(at, value)| (format!("k{at}"), value))
                    .collect(),
            ]
        }
        other => panic!("the contract uses a new type: {other:?}"),
    }
}

fn objects(schema: &Value) -> Vec<Value> {
    let properties = schema["properties"].as_object().unwrap();
    let choices: Map<String, Value> = properties
        .iter()
        .map(|(name, schema)| (name.clone(), Value::Array(examples(schema))))
        .collect();
    let full: Map<String, Value> = choices
        .iter()
        .map(|(name, values)| (name.clone(), values[0].clone()))
        .collect();
    let mut found = vec![Value::Object(full.clone())];
    for (name, values) in &choices {
        for value in values.as_array().unwrap().iter().skip(1) {
            let mut other = full.clone();
            other.insert(name.clone(), value.clone());
            found.push(Value::Object(other));
        }
    }
    let needed = required(schema);
    let mut least = full;
    least.retain(|name, _| needed.contains(name.as_str()));
    found.push(Value::Object(least));
    found
}

/// The document with everything the contract fills in when it is left out.
fn completed(schema: &Value, value: &Value) -> Value {
    let schema = resolve(schema);
    if let Some(choices) = alternatives(schema) {
        let fitting = choices
            .iter()
            .find(|choice| problems(choice, value).is_empty());
        return fitting.map_or_else(|| value.clone(), |choice| completed(choice, value));
    }
    match value {
        Value::Array(items) => items
            .iter()
            .map(|item| completed(&schema["items"], item))
            .collect(),
        Value::Object(given) if schema.get("properties").is_some() => {
            let properties = schema["properties"].as_object().unwrap();
            let fill = |name: &String, schema: &Value| {
                let value = given.get(name).cloned().unwrap_or_else(|| {
                    let empty = || match kind(resolve(schema)) {
                        "object" => json!({}),
                        "array" => json!([]),
                        _ => Value::Null,
                    };
                    schema.get("default").cloned().unwrap_or_else(empty)
                });
                (name.clone(), completed(schema, &value))
            };
            properties
                .iter()
                .map(|(name, schema)| fill(name, schema))
                .collect()
        }
        Value::Object(given) => given
            .iter()
            .map(|(name, value)| (name.clone(), completed(map_values(schema), value)))
            .collect(),
        other => other.clone(),
    }
}

// --- a small validator -------------------------------------------------------------------

type Check = fn(&str) -> bool;

fn is_id(text: &str, letter: char, most: usize) -> bool {
    let digits = text.strip_prefix(letter).unwrap_or_default();
    (1..=most).contains(&digits.len()) && digits.bytes().all(|b| b.is_ascii_digit())
}

/// Every pattern in the contract. Those that requests need are part of the crate.
const PATTERNS: &[(&str, Check)] = &[
    (r"^f\d{1,5}$", |text| is_id(text, 'f', 5)),
    (r"^n\d{1,4}$", |text| is_id(text, 'n', 4)),
    (r"^s\d{1,3}$", |text| is_id(text, 's', 3)),
    ("^[a-z][a-z0-9-]{0,47}$", is_name),
    ("^[A-Za-z0-9@][A-Za-z0-9._/@=+-]{0,199}$", is_revision),
    ("^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", is_ticket),
    ("^[A-Za-z0-9_-]{8,100}$", is_submission_key),
    (r"^e[1-9]\d{0,4}$", is_evidence),
];

fn pattern(text: &str) -> Check {
    let known = PATTERNS.iter().find(|(pattern, _)| *pattern == text);
    known
        .unwrap_or_else(|| panic!("the contract has a new pattern: {text}"))
        .1
}

/// What is wrong with a document, or nothing.
pub(crate) fn problems(schema: &Value, value: &Value) -> Vec<String> {
    let schema = resolve(schema);
    if let Some(choices) = alternatives(schema) {
        let all: Vec<_> = choices.iter().map(|one| problems(one, value)).collect();
        let fits = all.iter().any(Vec::is_empty);
        return if fits { vec![] } else { all.concat() };
    }
    let mut found = vec![];
    let mut expect = |ok: bool, what: &str| {
        if !ok {
            found.push(format!("{value} against {what}"));
        }
    };
    if let Some(only) = schema.get("const") {
        expect(value == only, "const");
    }
    if let Some(values) = schema.get("enum").and_then(Value::as_array) {
        expect(values.contains(value), "enum");
    }
    expect(
        match kind(schema) {
            "" => true,
            "null" => value.is_null(),
            "boolean" => value.is_boolean(),
            "integer" => value.is_i64() || value.is_u64(),
            "number" => value.is_number(),
            "string" => value.is_string(),
            "array" => value.is_array(),
            "object" => value.is_object(),
            other => panic!("the contract uses a new type: {other}"),
        },
        "type",
    );
    let limit = |word: &str| schema.get(word).and_then(Value::as_f64);
    let mut between = |size: usize, least: &str, most: &str| {
        let size = size as f64;
        expect(limit(least).is_none_or(|limit| size >= limit), least);
        expect(limit(most).is_none_or(|limit| size <= limit), most);
    };
    match value {
        Value::String(text) => {
            between(text.chars().count(), "minLength", "maxLength");
            if let Some(name) = schema.get("pattern").and_then(Value::as_str) {
                expect(pattern(name)(text), "pattern");
            }
        }
        Value::Array(items) => {
            between(items.len(), "minItems", "maxItems");
            found.extend(items.iter().flat_map(|i| problems(&schema["items"], i)));
        }
        Value::Object(given) => {
            between(given.len(), "minProperties", "maxProperties");
            for name in required(schema) {
                expect(given.contains_key(name), name);
            }
            for (name, value) in given {
                let own = schema.get("properties").and_then(|all| all.get(name));
                let matching = schema.get("patternProperties").and_then(Value::as_object);
                let by_pattern = matching.and_then(|all| {
                    all.iter()
                        .find(|(text, _)| pattern(text)(name))
                        .map(|(_, schema)| schema)
                });
                let other = schema.get("additionalProperties").filter(|s| s.is_object());
                match own.or(by_pattern).or(other) {
                    Some(schema) => found.extend(problems(schema, value)),
                    None => found.push(format!("{name} is not in the contract")),
                }
            }
        }
        Value::Number(_) => {
            expect(
                schema
                    .get("minimum")
                    .is_none_or(|m| value.as_f64() >= m.as_f64()),
                "minimum",
            );
            expect(
                schema
                    .get("maximum")
                    .is_none_or(|m| value.as_f64() <= m.as_f64()),
                "maximum",
            );
        }
        _ => {}
    }
    found
}

fn component_problems(name: &str, value: &impl Serialize) -> Vec<String> {
    problems(component(name), &serde_json::to_value(value).unwrap())
}

// --- answers -----------------------------------------------------------------------------

type RoundTrip = fn(Value) -> Result<Value, String>;

fn round_trip<T: Serialize + DeserializeOwned>(value: Value) -> Result<Value, String> {
    let read: T = serde_json::from_value(value).map_err(|error| error.to_string())?;
    serde_json::to_value(read).map_err(|error| error.to_string())
}

macro_rules! answers {
    ($($name:ident),+ $(,)?) => {
        const ANSWERS: &[(&str, RoundTrip)] = &[$((stringify!($name), round_trip::<$name>)),+];
    };
}

answers! {
    Account, AccountSignIn, AgentEvidence, AgentFinding, AgentSource, Answer, Assessment, ChangeStats, Citation,
    Condition, ContextReport, Coverage, Detail, Diff, DiffFile, DiffRow, ErrorBody,
    ErrorResponse, Evidence, Fact, Finding, Found, GraphEdge, GraphNode, GraphView, Handed, Health, Item,
    Lookup, Me, ModelSummary, NameReport, PassReport, PendingFile, Pin, ProfileSummary, Question,
    QuestionPage, QuestionRequest, QuestionSummary, Review, ReviewPage, ReviewRequest,
    ReviewResult, ReviewState, ReviewSummary, Selection, SentReport, Shown, ShownReport, SignIn,
    Source, SourceCoverage, SourceReport, SourceTable, Statement, Told, UsageReport, UsageRow,
    UsageTotal,
}

/// Components that only ever travel to the server.
const ONLY_SENT: &[&str] = &[
    "AgentLookup",
    "AwsCredential",
    "BasicCredential",
    "BearerCredential",
    "ContextRequest",
    "LookupRequest",
];

macro_rules! known_values {
    ($($name:ident),+ $(,)?) => {
        fn known_values() -> BTreeSet<&'static str> {
            [$($name::ALL.iter().map(|value| value.as_str()).collect::<Vec<_>>()),+].concat().into_iter().collect()
        }
    };
}

known_values! {
    AccountPurpose, AgentNotice, Basis, CallStatus, Category, Confidence, CredentialKind,
    EvidenceRole, FileStatus, HealthStatus, ModelSdk, NodeChange, Operator, PassStatus, Phase,
    Resolution, ReviewState, Rollout, RowKind, Severity, Side, Signal, SignInMethod, SourceRole,
    Tool, Verdict,
}

#[test]
fn every_component_has_a_type() {
    let modelled: BTreeSet<&str> = ANSWERS
        .iter()
        .map(|(name, _)| *name)
        .chain(ONLY_SENT.iter().copied())
        .collect();
    let contract: BTreeSet<&str> = contract()["components"]["schemas"]
        .as_object()
        .unwrap()
        .keys()
        .map(String::as_str)
        .collect();
    assert_eq!(modelled, contract);
}

#[test]
fn types_read_and_write_every_documented_answer() {
    for (name, round_trip) in ANSWERS {
        let schema = component(name);
        for example in examples(schema) {
            let written = round_trip(example.clone())
                .unwrap_or_else(|error| panic!("{name} cannot read {example}: {error}"));
            let mut expected = completed(schema, &example);
            withhold(&mut expected);
            assert_eq!(written, expected, "{name}");
        }
    }
}

/// Takes out the one thing that is read but never written.
fn withhold(value: &mut Value) {
    match value {
        Value::Object(fields) => {
            fields.remove("client_secret");
            fields.values_mut().for_each(withhold);
        }
        Value::Array(items) => items.iter_mut().for_each(withhold),
        _ => {}
    }
}

#[test]
fn types_refuse_what_the_contract_does_not_allow() {
    for (name, round_trip) in ANSWERS {
        let schema = component(name);
        let Some(properties) = schema.get("properties").and_then(Value::as_object) else {
            continue;
        };
        let full = examples(schema).remove(0);
        for (field, schema) in properties {
            let nullable = problems(schema, &Value::Null).is_empty();
            if required(component(name)).contains(field.as_str()) && !nullable {
                let mut less = full.clone();
                less.as_object_mut().unwrap().remove(field);
                assert!(round_trip(less).is_err(), "{name} does not need {field}");
            }
            let mut wrong = vec![json!([[]]), json!([{"no": []}])];
            wrong.extend(known_values().iter().map(|value| json!(value)));
            if !nullable {
                wrong.push(Value::Null);
            }
            let closed = |value: &&Value| {
                !value.is_string() || !problems(schema, value)[0].ends_with("maxLength")
            };
            for value in wrong
                .iter()
                .filter(|value| !problems(schema, value).is_empty())
                .filter(closed)
                .filter(|value| !only_text_rules(schema, value))
            {
                let mut changed = full.clone();
                changed[field] = value.clone();
                assert!(
                    round_trip(changed).is_err(),
                    "{name}.{field} accepts {value}"
                );
            }
        }
    }
}

/// True when only the shape of a string is wrong. The client does not check that for
/// answers, because it never relies on it.
fn only_text_rules(schema: &Value, value: &Value) -> bool {
    value.is_string()
        && problems(schema, value)
            .iter()
            .any(|problem| problem.ends_with("pattern"))
}

// --- requests ----------------------------------------------------------------------------

fn full_review() -> NewReview {
    NewReview {
        related: [("storefront".to_owned(), NewSelection::change(7))].into(),
        tickets: vec!["SHOP-12".into()],
        pending: vec![
            NewPendingFile {
                path: "src/a.cs".into(),
                text: Some("class A {}\n".into()),
            },
            NewPendingFile {
                path: "src/b.cs".into(),
                text: None,
            },
        ],
        ..NewReview::new("backend", NewSelection::between("main", "topic/x"))
    }
}

#[test]
fn requests_follow_the_contract() {
    let full = full_review();
    full.check().unwrap();
    assert_eq!(component_problems("ReviewRequest", &full), [""; 0]);
    let sent = serde_json::to_value(&full).unwrap();
    let known = component("ReviewRequest")["properties"]
        .as_object()
        .unwrap();
    assert!(known.keys().all(|name| sent.get(name).is_some()), "{sent}");
    let small = NewReview::new("backend", NewSelection::change(1));
    assert_eq!(component_problems("ReviewRequest", &small), [""; 0]);
}

/// `value` has every property that the contract knows.
fn complete(name: &str, value: &impl Serialize) {
    assert_eq!(component_problems(name, value), [""; 0]);
    let sent = serde_json::to_value(value).unwrap();
    let known = component(name)["properties"].as_object().unwrap();
    assert!(known.keys().all(|name| sent.get(name).is_some()), "{sent}");
}

#[test]
fn questions_and_lookups_follow_the_contract() {
    let text = || "text".to_owned();
    let lookup = NewLookup {
        tool: Tool::Rows,
        about: text(),
        reference: text(),
        sources: vec![text()],
        revision: text(),
        first: 1,
        last: 2,
        since: text(),
        until: text(),
        table: text(),
        filters: vec![NewCondition {
            field: text(),
            op: Operator::Over,
            value: text(),
        }],
        group: vec![text()],
    };
    let question = NewQuestion {
        follows: Some("6f1c0d52-6a39-4a4e-9d5f-0b8f6f9c2a10".parse().unwrap()),
        lookups: vec![lookup.clone()],
        ..NewQuestion::new("company", "Why?")
    };
    question.check().unwrap();
    complete("Lookup", &lookup);
    complete("Condition", &lookup.filters[0]);
    complete("QuestionRequest", &question);
    let pending = [
        NewPendingFile {
            path: "src/a.cs".into(),
            text: Some("class A {}\n".into()),
        },
        NewPendingFile {
            path: "src/b.cs".into(),
            text: None,
        },
    ];
    let least = NewLookup::impact("change 1");
    let request = NewLookupRequest {
        profile: "company",
        lookup: &least,
        pending: &pending,
    };
    complete("PendingFile", &pending[0]);
    complete("PendingFile", &pending[1]);
    complete("LookupRequest", &request);
    let mut agent = AgentSession {
        profile: text(),
        id: "6f1c0d52-6a39-4a4e-9d5f-0b8f6f9c2a10".parse().unwrap(),
        most: Some(MAX_ROOM),
    };
    let task = |agent: &AgentSession, least: bool| {
        let (lookup, task) = (&lookup, "SHOP-12");
        let looking = NewAgentLookup {
            session: agent,
            lookup,
            pending: if least { &[] } else { &pending },
        };
        let starting = NewContextRequest {
            session: agent,
            task,
        };
        agent.check().unwrap();
        starting.check().unwrap();
        if least {
            assert_eq!(component_problems("AgentLookup", &looking), [""; 0]);
            assert_eq!(component_problems("ContextRequest", &starting), [""; 0]);
        } else {
            complete("AgentLookup", &looking);
            complete("ContextRequest", &starting);
        }
    };
    task(&agent, false);
    agent.most = None;
    task(&agent, true);
    let small = NewQuestion::new("company", "Why?");
    assert_eq!(component_problems("QuestionRequest", &small), [""; 0]);
}

#[test]
fn credentials_follow_the_contract() {
    let secret = || Secret::new("s");
    let expires_at = Some("2026-01-01T00:00:00Z".parse().unwrap());
    let bearer = Credential::Bearer {
        token: secret(),
        refresh_token: Some(secret()),
        expires_at,
    };
    let basic = Credential::Basic {
        username: "u".into(),
        password: secret(),
        expires_at,
    };
    let aws = Credential::Aws {
        access_key_id: "A".repeat(16),
        secret_access_key: secret(),
        session_token: secret(),
        expires_at,
    };
    for (name, credential) in [
        ("BearerCredential", bearer),
        ("BasicCredential", basic),
        ("AwsCredential", aws),
    ] {
        credential.check().unwrap();
        assert_eq!(component_problems(name, &credential), [""; 0]);
        let sent = serde_json::to_value(&credential).unwrap();
        let known = component(name)["properties"].as_object().unwrap();
        assert!(known.keys().all(|name| sent.get(name).is_some()), "{name}");
    }
}

#[test]
fn the_limits_this_side_checks_are_the_contracts() {
    let mut limits = BTreeSet::new();
    let both_ways = [
        "Condition",
        "Lookup",
        "PendingFile",
        "QuestionRequest",
        "ReviewRequest",
        "Selection",
    ];
    for name in both_ways.iter().chain(ONLY_SENT) {
        collect_limits(name, component(name), &mut limits);
    }
    let expected = [
        format!("AgentLookup.most maximum {MAX_ROOM}"),
        format!("AgentLookup.most minimum {MIN_ROOM}"),
        format!("AgentLookup.pending maxItems {MAX_PENDING_FILES}"),
        format!("AgentLookup.pending x-maxTotalLength {MAX_PENDING_TOTAL}"),
        format!("LookupRequest.pending maxItems {MAX_PENDING_FILES}"),
        format!("LookupRequest.pending x-maxTotalLength {MAX_PENDING_TOTAL}"),
        "AwsCredential.access_key_id maxLength 128".into(),
        "AwsCredential.access_key_id minLength 16".into(),
        "BasicCredential.username maxLength 256".into(),
        "BasicCredential.username minLength 1".into(),
        format!("Condition.field maxLength {MAX_FIELD}"),
        format!("Condition.value maxLength {MAX_FIELD_VALUE}"),
        format!("Lookup.about maxLength {MAX_ABOUT}"),
        format!("Lookup.filters maxItems {MAX_FILTERS}"),
        "Lookup.first minimum 0".into(),
        format!("Lookup.group maxItems {MAX_GROUP}"),
        "Lookup.last minimum 0".into(),
        format!("Lookup.reference maxLength {MAX_REFERENCE}"),
        format!("Lookup.revision maxLength {MAX_LOOKUP_REVISION}"),
        format!("Lookup.since maxLength {MAX_TIME}"),
        format!("Lookup.sources maxItems {MAX_SOURCES}"),
        format!("Lookup.table maxLength {MAX_TABLE}"),
        format!("Lookup.until maxLength {MAX_TIME}"),
        format!("ContextRequest.most maximum {MAX_ROOM}"),
        format!("ContextRequest.most minimum {MIN_ROOM}"),
        format!("ContextRequest.task maxLength {MAX_TASK}"),
        "ContextRequest.task minLength 1".into(),
        format!("PendingFile.path maxLength {MAX_PATH}"),
        "PendingFile.path minLength 1".into(),
        format!("PendingFile.text maxLength {MAX_PENDING_TEXT}"),
        format!("QuestionRequest.lookups maxItems {MAX_LOOKUPS}"),
        format!("QuestionRequest.question maxLength {MAX_QUESTION}"),
        "QuestionRequest.question minLength 1".into(),
        format!("ReviewRequest.pending maxItems {MAX_PENDING_FILES}"),
        format!("ReviewRequest.pending x-maxTotalLength {MAX_PENDING_TOTAL}"),
        format!("ReviewRequest.related maxProperties {MAX_RELATED}"),
        format!("ReviewRequest.tickets maxItems {MAX_TICKETS}"),
        "Selection.change minimum 1".into(),
    ];
    assert_eq!(limits, BTreeSet::from(expected));
}

fn collect_limits(at: &str, schema: &Value, limits: &mut BTreeSet<String>) {
    let object = schema.as_object().unwrap();
    for (word, value) in object {
        match (word.as_str(), value) {
            ("properties", Value::Object(all)) => {
                for (name, schema) in all {
                    collect_limits(&format!("{at}.{name}"), schema, limits);
                }
            }
            ("items", schema) => collect_limits(at, schema, limits),
            ("anyOf", Value::Array(all)) => {
                for schema in all {
                    collect_limits(at, schema, limits);
                }
            }
            (word, Value::Number(number)) if word != "default" => {
                limits.insert(format!("{at} {word} {}", number.as_f64().unwrap()));
            }
            _ => {}
        }
    }
}

#[test]
fn hand_written_patterns_agree_with_the_contract() {
    let long = |size: usize| "a".repeat(size);
    for (check, good, bad) in [
        (
            is_name as Check,
            vec!["a".into(), "a-1".into(), long(48)],
            vec![
                "".into(),
                "1a".into(),
                "A".into(),
                "a_".into(),
                "é".into(),
                long(49),
            ],
        ),
        (
            is_revision,
            vec!["@".into(), "v1.2/x@=+-_".into(), long(200)],
            vec![
                "".into(),
                "-a".into(),
                "a b".into(),
                "a:b".into(),
                long(201),
            ],
        ),
        (
            is_ticket,
            vec!["A-1_b".into(), "9".into(), long(64)],
            vec!["".into(), "-A".into(), "A.1".into(), long(65)],
        ),
        (
            is_submission_key,
            vec!["12345678".into(), "_-_-_-_-".into(), long(100)],
            vec!["1234567".into(), "1234567 ".into(), long(101)],
        ),
        (
            is_evidence,
            vec!["e1".into(), "e10".into(), "e99999".into()],
            vec![
                "".into(),
                "e".into(),
                "e0".into(),
                "e01".into(),
                "e1/x".into(),
                "e100000".into(),
                "1".into(),
            ],
        ),
    ] {
        let accepts = |text: &String| check(text);
        assert!(
            good.iter().all(accepts) && !bad.iter().any(accepts),
            "{good:?}"
        );
    }
}

/// What an answer type is called in the contract: `Me`, `[Account]` or nothing.
fn schema_name(schema: &Value) -> String {
    match schema["type"].as_str() {
        Some("array") => format!("[{}]", schema_name(&schema["items"])),
        _ => {
            let reference = schema["$ref"].as_str().unwrap_or_default();
            reference.rsplit('/').next().unwrap().to_owned()
        }
    }
}

fn rust_name(name: &str) -> String {
    match name.strip_prefix("alloc::vec::Vec<") {
        Some(item) => format!("[{}]", rust_name(item.trim_end_matches('>'))),
        None => name.rsplit("::").next().unwrap().replace("()", ""),
    }
}

#[test]
fn every_operation_of_the_contract_is_implemented_as_described() {
    let mut documented = BTreeSet::new();
    for (path, operations) in contract()["paths"].as_object().unwrap() {
        for (method, operation) in operations.as_object().unwrap() {
            let parameters = operation["parameters"].as_array();
            let mut query: Vec<_> = parameters
                .into_iter()
                .flatten()
                .filter(|parameter| parameter["in"] == "query")
                .map(|parameter| parameter["name"].as_str().unwrap())
                .collect();
            query.sort_unstable();
            let (status, answer) = operation["responses"]
                .as_object()
                .unwrap()
                .iter()
                .find(|(status, _)| status.starts_with('2'))
                .unwrap();
            let schema = &answer["content"]["application/json"]["schema"];
            documented.insert(format!(
                "{} {path} {query:?} -> {status} {} public={} body={}",
                method.to_uppercase(),
                schema_name(schema),
                operation.get("security").is_none(),
                operation.get("requestBody").is_some(),
            ));
        }
    }
    let implemented: BTreeSet<_> = crate::client::all()
        .into_iter()
        .map(|(method, path, query, status, public, body, answer)| {
            let answer = rust_name(answer);
            format!("{method} {path} {query:?} -> {status} {answer} public={public} body={body}")
        })
        .collect();
    let differences: Vec<_> = implemented.symmetric_difference(&documented).collect();
    assert!(differences.is_empty(), "{differences:#?}");
}

#[test]
fn the_submission_key_is_the_only_header_and_only_where_something_starts() {
    let headers: Vec<_> = contract()["paths"]
        .as_object()
        .unwrap()
        .values()
        .flat_map(|operations| operations.as_object().unwrap().values())
        .flat_map(|operation| operation["parameters"].as_array().into_iter().flatten())
        .filter(|parameter| parameter["in"] == "header")
        .map(|parameter| parameter["name"].as_str().unwrap().to_lowercase())
        .collect();
    assert_eq!(headers, ["idempotency-key"; 2]);
}
