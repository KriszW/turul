use super::{ACCENT, MUTED, Page, WARN};
use eframe::egui::{self, Color32, RichText, Ui};
use serde_json::Value;
use std::collections::HashMap;
use turul_sdk::{Comparison, Graph, NewReview, Profile, Review};

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or("-")
}

fn items(value: &Value) -> &[Value] {
    value.as_array().map_or(&[], Vec::as_slice)
}

pub fn profile(ui: &mut Ui, p: &Profile) {
    ui.group(|ui| {
        ui.strong(format!("{}   /   {} ({})", p.name, p.primary, p.kind));
        if !p.related.is_empty() {
            ui.label(format!("Related repositories: {}", p.related.join(", ")));
        }
        if !p.context.is_empty() {
            ui.label(format!("Live context: {}", p.context.join(", ")));
        }
        if let Some(critic) = &p.verifier {
            ui.colored_label(
                WARN,
                format!(
                    "AI review: {}   /   Verification: {critic}",
                    p.reviewers.join(", ")
                ),
            );
            ui.label("Only structural evidence is shared. Model usage may be billable.");
        } else {
            ui.colored_label(ACCENT, "Deterministic review   /   No model calls");
        }
    });
}

pub fn submit(ui: &mut Ui, profiles: &[Profile], form: &mut NewReview) -> bool {
    ui.label("1   Choose a context profile");
    egui::ComboBox::from_id_salt("profile")
        .selected_text(&form.profile)
        .show_ui(ui, |ui| {
            for p in profiles {
                ui.selectable_value(&mut form.profile, p.name.clone(), &p.name);
            }
        });
    let Some(p) = profiles.iter().find(|p| p.name == form.profile) else {
        ui.colored_label(
            WARN,
            "No profiles available. Ask the operator to check your grants.",
        );
        return false;
    };
    profile(ui, p);
    ui.add_space(10.);
    ui.label("2   Compare committed revisions");
    ui.colored_label(
        MUTED,
        match p.kind.as_str() {
            "local-git" => "HEAD~1 to HEAD reviews the last commit, not your working tree.",
            "perforce" => "Enter two submitted changelist numbers.",
            _ => "Use two commit IDs or remote refs, not local Git expressions.",
        },
    );
    for (name, value) in [("Base", &mut form.base), ("Head", &mut form.head)] {
        ui.horizontal(|ui| {
            ui.label(name);
            ui.add(egui::TextEdit::singleline(value).desired_width(380.));
        });
    }
    let valid = form.base != form.head
        && [&form.base, &form.head].iter().all(|s| {
            !s.is_empty()
                && s.len() <= 200
                && !s.contains(char::is_whitespace)
                && (p.kind == "local-git" || !s.contains('~'))
                && (p.kind != "perforce" || s.parse::<u64>().is_ok_and(|n| n > 0))
        });
    if !valid {
        ui.colored_label(WARN, "Choose two different valid revisions to continue.");
    }
    ui.add_enabled(
        valid,
        egui::Button::new(RichText::new("Start review").strong().color(ACCENT)),
    )
    .clicked()
}

pub fn history(ui: &mut Ui, jobs: &[Value]) -> Option<String> {
    if jobs.is_empty() {
        ui.heading("No reviews yet");
        ui.label("Select New review to compare your first pair of revisions.");
    }
    let mut open = None;
    for row in jobs {
        let status = text(&row["status"]);
        let id = text(&row["id"]);
        ui.group(|ui| {
            ui.set_min_width(ui.available_width());
            ui.horizontal_wrapped(|ui| {
                if ui.button("Open").clicked() {
                    open = Some(id.to_owned());
                }
                ui.colored_label(if status == "completed" { ACCENT } else { WARN }, status);
                ui.strong(text(&row["profile"]));
                ui.monospace(id.chars().take(12).collect::<String>());
                ui.colored_label(MUTED, text(&row["created"]).replace('T', " "));
            });
        });
    }
    open
}

fn note(ui: &mut Ui, finding: &Value) {
    ui.group(|ui| {
        ui.horizontal_wrapped(|ui| {
            ui.colored_label(WARN, text(&finding["severity"]).to_uppercase());
            ui.strong(text(&finding["title"]));
        });
        ui.monospace(format!(
            "{}:{}   ({})",
            text(&finding["path"]),
            finding["line"],
            text(&finding["side"])
        ));
        ui.label(text(&finding["detail"]));
    });
}

fn facts(ui: &mut Ui, value: &Value) {
    match value {
        Value::Object(fields) => {
            for (key, field) in fields {
                if field.is_object() || field.is_array() {
                    ui.collapsing(key, |ui| facts(ui, field));
                } else {
                    ui.horizontal_wrapped(|ui| {
                        ui.colored_label(MUTED, key);
                        ui.label(
                            field
                                .as_str()
                                .map(str::to_owned)
                                .unwrap_or_else(|| field.to_string()),
                        );
                    });
                }
            }
        }
        Value::Array(records) => {
            for record in records {
                ui.group(|ui| facts(ui, record));
            }
        }
        _ => {
            ui.label(value.to_string());
        }
    }
}

pub fn findings(ui: &mut Ui, review: &Review) -> Option<Page> {
    let mut target = None;
    ui.horizontal_wrapped(|ui| {
        ui.colored_label(ACCENT, &review.status);
        ui.monospace(&review.id);
    });
    if let Some(error) = &review.error {
        ui.colored_label(WARN, error);
        ui.label("Check revisions, permissions and provider availability before starting another review.");
        return None;
    }
    let Some(data) = &review.result else {
        ui.label("Waiting for the worker. Status updates automatically.");
        return None;
    };
    let findings = items(&data["findings"]);
    ui.heading(format!(
        "{} findings   /   {} semantic changes",
        findings.len(),
        items(&data["changes"]).len()
    ));
    ui.label(format!(
        "{} mode   /   {} candidates evaluated",
        text(&data["mode"]),
        data["candidate_count"]
    ));
    ui.horizontal(|ui| {
        if ui.button("View changes").clicked() {
            target = Some(Page::Changes);
        }
        if ui.button("Explore graph").clicked() {
            target = Some(Page::Graph);
        }
    });
    for finding in findings {
        note(ui, finding);
    }
    ui.colored_label(MUTED, text(&data["coverage"]));
    for side in ["base", "head"] {
        let skipped = items(&data["unparsed_files"][side]);
        let unsupported = data["unsupported_files"][side].as_u64().unwrap_or(0);
        if !skipped.is_empty() || unsupported > 0 {
            ui.colored_label(
                WARN,
                format!(
                    "{side}: {} unparsed, {unsupported} unsupported text files",
                    skipped.len()
                ),
            );
            for path in skipped {
                ui.monospace(text(path));
            }
        }
    }
    ui.collapsing("Pinned revisions", |ui| facts(ui, &data["revisions"]));
    if data["live_context"]
        .as_object()
        .is_some_and(|v| !v.is_empty())
    {
        ui.collapsing("Live context (sensitive)", |ui| {
            facts(ui, &data["live_context"])
        });
    }
    if !items(&data["observations"]).is_empty() {
        ui.collapsing("Review-time observations", |ui| {
            facts(ui, &data["observations"])
        });
    }
    target
}

fn line(ui: &mut Ui, number: Option<usize>, raw: &str, color: Color32) {
    let code = raw.trim_end_matches(['\r', '\n']).replace('\t', "    ");
    let label = number.map(|n| format!("{n:4}  {code}")).unwrap_or_default();
    ui.label(RichText::new(label).monospace().color(color));
}

pub fn comparison(ui: &mut Ui, diff: &Comparison, findings: &[Value]) -> Option<usize> {
    let Some(current) = diff.selected.and_then(|i| diff.files.get(i)) else {
        ui.label("No changed text files.");
        return None;
    };
    let mut next = None;
    egui::ComboBox::from_id_salt("changed-file")
        .selected_text(current)
        .show_ui(ui, |ui| {
            for (i, path) in diff.files.iter().enumerate() {
                if ui
                    .selectable_label(Some(i) == diff.selected, path)
                    .clicked()
                {
                    next = Some(i);
                }
            }
        });
    if let Some(reason) = &diff.omitted {
        ui.colored_label(WARN, reason);
    }
    ui.columns(2, |cols| {
        cols[0].strong("Base revision");
        cols[1].strong("Head revision");
    });
    ui.separator();
    ui.spacing_mut().item_spacing.y = 3.;
    for row in &diff.rows {
        let unchanged = row.kind == "equal";
        ui.columns(2, |cols| {
            line(
                &mut cols[0],
                row.base,
                &row.left,
                if unchanged { MUTED } else { Color32::LIGHT_RED },
            );
            line(
                &mut cols[1],
                row.head,
                &row.right,
                if unchanged { MUTED } else { ACCENT },
            );
        });
        for &i in &row.findings {
            if let Some(finding) = findings.get(i) {
                note(ui, finding);
            }
        }
    }
    next
}

#[derive(Default)]
pub struct Explorer {
    pub query: String,
    pub hits: Option<Vec<Value>>,
    focus: Option<String>,
    impact: bool,
}

fn symbol(node: &Value) -> String {
    format!(
        "{}  /  {}  /  {}",
        text(&node["name"]),
        text(&node["kind"]),
        text(&node["revision"])
    )
}

impl Explorer {
    pub fn show(&mut self, ui: &mut Ui, graph: &Graph) -> Option<bool> {
        let mut action = None;
        ui.horizontal_wrapped(|ui| {
            ui.add(egui::TextEdit::singleline(&mut self.query).hint_text("Symbol name"));
            ui.add_enabled_ui(!self.query.trim().is_empty(), |ui| {
                if ui.button("Search").clicked() {
                    action = Some(false);
                }
                if ui.button("Impact").clicked() {
                    action = Some(true);
                }
            });
            if ui.button("All symbols").clicked() {
                self.hits = None;
                self.focus = None;
            }
        });
        let nodes: HashMap<_, _> = graph.nodes.iter().map(|n| (text(&n["id"]), n)).collect();
        let list = self.hits.as_ref().unwrap_or(&graph.nodes);
        if self.hits.is_some() {
            ui.heading(if self.impact {
                "Downstream impact"
            } else {
                "Search results"
            });
        }
        ui.label(format!(
            "{} symbols shown   /   {} relationships",
            list.len(),
            graph.edges.len()
        ));
        let selected = self
            .focus
            .as_deref()
            .and_then(|id| nodes.get(id).copied())
            .or_else(|| list.first());
        if let Some(node) = selected {
            ui.group(|ui| {
                ui.colored_label(ACCENT, symbol(node));
                ui.monospace(format!("{}:{}", text(&node["path"]), node["line"]));
                let id = text(&node["id"]);
                let mut edges = graph
                    .edges
                    .iter()
                    .filter(|e| e["source"] == id || e["target"] == id);
                for edge in edges.by_ref().take(50) {
                    let outgoing = edge["source"] == id;
                    let other = text(&edge[if outgoing { "target" } else { "source" }]);
                    if let Some(peer) = nodes.get(other) {
                        ui.horizontal_wrapped(|ui| {
                            let (rect, _) =
                                ui.allocate_exact_size(egui::vec2(38., 24.), egui::Sense::hover());
                            let (from, to) = if outgoing {
                                (rect.left_center(), rect.right_center())
                            } else {
                                (rect.right_center(), rect.left_center())
                            };
                            ui.painter().circle_filled(from, 3., ACCENT);
                            ui.painter()
                                .arrow(from, to - from, egui::Stroke::new(1.5_f32, ACCENT));
                            ui.strong(text(&edge["kind"]));
                            if ui.button(symbol(peer)).clicked() {
                                self.focus = Some(other.to_owned());
                            }
                            ui.small(format!(
                                "{}   {}:{}",
                                text(&edge["provenance"]),
                                text(&edge["path"]),
                                edge["line"]
                            ));
                        });
                    }
                }
                if edges.next().is_some() {
                    ui.colored_label(
                        WARN,
                        "Showing 50 relationships. Export the graph for all edges.",
                    );
                }
            });
        }
        ui.label("Select a symbol to follow its incoming and outgoing edges.");
        egui::ScrollArea::vertical()
            .id_salt("symbols")
            .max_height(310.)
            .show_rows(ui, 30., list.len(), |ui, range| {
                for n in &list[range] {
                    if ui
                        .selectable_label(
                            false,
                            format!("{}   {}:{}", symbol(n), text(&n["path"]), n["line"]),
                        )
                        .clicked()
                    {
                        self.focus = Some(text(&n["id"]).to_owned());
                    }
                }
            });
        if let Some(impact) = action {
            self.focus = None;
            self.impact = impact;
        }
        action
    }
}

pub fn usage(ui: &mut Ui, rows: &[Value]) {
    if rows.is_empty() {
        ui.label("No model calls recorded for this account.");
    }
    for row in rows {
        let count = |key: &str| {
            row[key]
                .as_u64()
                .map_or_else(|| "unknown".to_owned(), |v| v.to_string())
        };
        ui.group(|ui| {
            ui.strong(format!(
                "{}   /   {}   /   {}",
                text(&row["provider"]),
                text(&row["model"]),
                text(&row["phase"])
            ));
            ui.label(format!(
                "{} calls   |   {} input tokens   |   {} output tokens",
                count("calls"),
                count("input_tokens"),
                count("output_tokens")
            ));
            ui.label(format!(
                "Cache read: {}   /   write: {}   /   nano-AIU: {}",
                count("cache_read"),
                count("cache_write"),
                count("nano_aiu")
            ));
            let usd = |key: &str| {
                row[key]
                    .as_f64()
                    .map_or_else(|| "unknown".to_owned(), |n| format!("${n:.6}"))
            };
            ui.colored_label(
                ACCENT,
                format!(
                    "Estimated: {}   /   Actual: {}",
                    usd("estimated_usd"),
                    usd("actual_usd")
                ),
            );
        });
    }
}
