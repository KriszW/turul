//! `turul mcp`: review evidence for coding agents.
//!
//! An agent may pass on whatever it reads, so it gets only the evidence that the server
//! made for agents. Failures have fixed texts, because the texts of the server can name
//! repositories, accounts and people.

use std::future::Future;
use std::sync::Arc;

use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, ErrorData,
    Implementation, JsonObject, ListToolsResult, PaginatedRequestParams, ServerCapabilities,
    ServerConfig, Tool, ToolAnnotations,
};
use rmcp::service::RequestContext;
use rmcp::transport::stdio;
use rmcp::{RoleServer, ServerHandler, ServiceExt};
use serde_json::{Value, json};
use turul_sdk::error::Result;
use turul_sdk::{Client, Error, Kind, ReviewName};

const TOOL: &str = "review_evidence";

const DESCRIPTION: &str = "\
Reads what a finished Turul code review proved or claims about a change: findings with rule, \
category, severity, confidence, basis and order of deployment, and the facts behind them. \
\"deterministic\" findings are proven from the code, \"model\" findings are claims that were \
checked. IDs such as n1, f1 and s1 connect findings, facts and sources only within one answer. \
Names, paths, titles and source are withheld. An empty list of findings does not prove that a \
change is safe.";

const INSTRUCTIONS: &str = "\
Read the evidence of code reviews that the signed-in person may see. A person asks for reviews \
and reads their details with the turul program.";

struct Evidence {
    client: Client,
    tool: Tool,
}

impl Evidence {
    fn new(client: Client) -> Self {
        let schema = json!({
            "type": "object",
            "properties": {
                "review": {
                    "type": "string",
                    "description": "The ID of the review, at least its first four characters, \
                        or \"latest\" for the newest review.",
                    "default": "latest",
                },
            },
            "additionalProperties": false,
        });
        let schema: JsonObject = schema.as_object().cloned().unwrap_or_default();
        let annotations = ToolAnnotations::with_title("Evidence of a code review")
            .read_only(true)
            .idempotent(true)
            .open_world(false);
        Self {
            client,
            tool: Tool::new(TOOL, DESCRIPTION, Arc::new(schema)).with_annotations(annotations),
        }
    }
}

impl ServerHandler for Evidence {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(Implementation::new("turul", env!("CARGO_PKG_VERSION")))
            .with_instructions(INSTRUCTIONS)
    }

    fn list_tools(
        &self,
        _: Option<PaginatedRequestParams>,
        _: RequestContext<RoleServer>,
    ) -> impl Future<Output = std::result::Result<ListToolsResult, ErrorData>> + Send + '_ {
        std::future::ready(Ok(ListToolsResult::with_all_items(vec![self.tool.clone()])))
    }

    fn get_tool(&self, name: &str) -> Option<Tool> {
        (name == TOOL).then(|| self.tool.clone())
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        _: RequestContext<RoleServer>,
    ) -> std::result::Result<CallToolResponse, ErrorData> {
        if request.name != TOOL {
            return Err(ErrorData::invalid_params("there is no such tool", None));
        }
        let name = match asked(request.arguments.unwrap_or_default()) {
            Ok(name) => name,
            Err(problem) => return Ok(refusal(problem).into()),
        };
        let client = self.client.clone();
        let answer = tokio::task::spawn_blocking(move || read(&client, &name)).await;
        let result = match answer {
            Ok(Ok(evidence)) => CallToolResult::structured(evidence),
            Ok(Err(error)) => refusal(explain(&error)),
            Err(_) => refusal("the evidence cannot be read"),
        };
        Ok(result.into())
    }
}

const NAME: &str = "the review must be an ID, at least its first four characters, or \"latest\"";

fn asked(mut arguments: JsonObject) -> std::result::Result<ReviewName, &'static str> {
    let name = match arguments.remove("review") {
        None | Some(Value::Null) => ReviewName::Latest,
        Some(Value::String(name)) => ReviewName::parse(&name).map_err(|_| NAME)?,
        Some(_) => return Err(NAME),
    };
    if arguments.is_empty() {
        Ok(name)
    } else {
        Err("the only argument is \"review\"")
    }
}

fn read(client: &Client, name: &ReviewName) -> Result<Value> {
    let evidence = client.evidence(client.find(name)?)?;
    serde_json::to_value(evidence).map_err(|_| Error::local("the evidence is not JSON"))
}

fn refusal(problem: &str) -> CallToolResult {
    CallToolResult::error(vec![ContentBlock::text(problem)])
}

fn explain(error: &Error) -> &'static str {
    match error.kind {
        Kind::Invalid => "several reviews start like this; use the whole ID",
        Kind::NotSignedIn => "nobody is signed in; a person must run \"turul login\"",
        Kind::Denied => "access to this review is denied or cannot be confirmed now",
        Kind::NotFound => "there is no such review",
        Kind::Conflict => "the review has no evidence: it has not finished, or it failed",
        Kind::Expired => "the server no longer keeps the evidence of this review",
        Kind::Unavailable => "the Turul server cannot be reached now; try again later",
        Kind::Protocol | Kind::Stopped | Kind::Local => "the evidence cannot be read",
    }
}

/// Serves until the agent closes standard input.
pub fn serve(client: Client) -> Result<()> {
    let failed = |_| Error::local("the MCP connection failed");
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|error| Error::local(format!("the MCP server cannot start: {error}")))?;
    runtime.block_on(async {
        match Evidence::new(client).serve(stdio()).await {
            Ok(running) => running.waiting().await.map(|_| ()).map_err(|_| failed(())),
            // The agent left before it said hello.
            Err(_) => Err(failed(())),
        }
    })?;
    // A request that is still on its way must not keep the program alive.
    runtime.shutdown_background();
    Ok(())
}
