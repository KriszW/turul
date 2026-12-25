//! One review and its parts.

use eframe::egui;
use egui::{CollapsingHeader, Frame, RichText, Ui};
use turul_sdk::Text;
use turul_sdk::app::{Load, Question, Section};
use turul_sdk::describe::{AGENT_EVIDENCE, ESTIMATES, NO_CONTEXT, NO_USAGE, Rank, count, when};
use turul_sdk::models::{ContextReport, Finding, Review, ReviewResult, UsageReport};
use uuid::Uuid;

use crate::Window;
use crate::look::{self, Tone, pane, tone_of};

/// Where the person is in the open review.
pub struct Look {
    pub id: Uuid,
    pub section: Section,
    /// The claim whose code should be shown as soon as the file is there.
    pub jump: Option<Text>,
    /// The row that the diff has to scroll to.
    pub row: Option<usize>,
    /// The first row of the diff that is in view.
    pub top: usize,
    /// How far the code is scrolled sideways.
    pub sideways: f32,
    /// The graph node that is described.
    pub node: Option<Text>,
}

impl Look {
    pub fn new(id: Uuid) -> Self {
        Self {
            id,
            section: Section::Overview,
            jump: None,
            row: None,
            top: 0,
            sideways: 0.0,
            node: None,
        }
    }
}

impl Window {
    pub fn turn_to(&mut self, ui: &Ui, section: Section) {
        if let Some(look) = &mut self.look {
            *look = Look {
                section,
                ..Look::new(look.id)
            };
        }
        self.start_over(ui);
    }

    pub fn review(&mut self, ui: &mut Ui) {
        let (Some(open), Some(look)) = (&self.app.open, &self.look) else {
            return;
        };
        let (id, section) = (open.id, look.section);
        let Some(review) = open.review.value.clone() else {
            let note = open.review.note().unwrap_or_default();
            Tone::Careful.show(ui, note);
            return;
        };
        let is_running = open.is_running();
        let note = open.review.error.is_some().then(|| open.review.note());
        ui.horizontal_wrapped(|ui| {
            ui.heading(review.heading());
            if ui.button("Refresh").clicked() {
                self.app.refresh_with(section);
            }
            if is_running && ui.button("Stop").clicked() {
                self.app.ask(Question::Cancel(id));
            }
        });
        tone_of(review.state, review.findings).show(ui, review.outcome());
        if let Some(note) = note.flatten() {
            Tone::Careful.show(ui, note);
        }
        let mut turn = None;
        ui.horizontal_wrapped(|ui| {
            for (index, part) in Section::ALL.into_iter().enumerate() {
                let name = format!("{} {}", index + 1, part.title());
                if ui.selectable_label(part == section, name).clicked() {
                    turn = Some(part);
                }
            }
        });
        ui.separator();
        let missing = review.no_result();
        if let Some(missing) =
            missing.filter(|_| !matches!(section, Section::Overview | Section::Usage))
        {
            ui.label(missing);
        } else {
            self.part(ui, section, &review);
        }
        if let Some(part) = turn {
            self.turn_to(ui, part);
        }
    }

    fn part(&mut self, ui: &mut Ui, section: Section, review: &Review) {
        let Some(open) = &self.app.open else { return };
        match section {
            Section::Overview => pane(ui, "overview", |ui| overview(ui, review)),
            Section::Findings => {
                if let Some(result) = &review.result {
                    self.findings(ui, result);
                }
            }
            Section::Context => part(ui, "context", &open.context, context),
            Section::Usage => part(ui, "usage", &open.usage, usage),
            Section::Evidence => part(ui, "evidence", &open.evidence, |ui, evidence| {
                ui.label(AGENT_EVIDENCE);
                let json = serde_json::to_string_pretty(evidence).unwrap_or_default();
                ui.monospace(json);
            }),
            Section::Diff => self.diff(ui, review),
            Section::Graph => self.graph(ui),
        }
    }

    fn findings(&mut self, ui: &mut Ui, result: &ReviewResult) {
        let mut code = None;
        pane(ui, "findings", |ui| {
            if result.findings.is_empty() {
                ui.label("There are no findings.");
            }
            let gaps = result.gaps().len();
            if gaps > 0 {
                let gaps = count(gaps as u64, "gap");
                let more = "in what was looked at, so there may be more. See Overview.";
                Tone::Careful.show(ui, format!("{gaps} {more}"));
            }
            let mut show = |ui: &mut Ui, claims: &[Finding]| {
                for claim in claims {
                    if let Some(place) = card(ui, claim, &mut self.fresh) {
                        code = Some((claim.fingerprint.clone(), place));
                    }
                }
            };
            show(ui, &result.findings);
            if !result.signals.is_empty() {
                ui.add_space(8.0);
                ui.heading("Signals");
                ui.label(Rank::Signal.note().unwrap_or_default());
                show(ui, &result.signals);
            }
            if !result.dismissed.is_empty() {
                ui.add_space(8.0);
                let claims = count(result.dismissed.len() as u64, "refuted claim");
                CollapsingHeader::new(claims).show(ui, |ui| {
                    ui.label(Rank::Refuted.note().unwrap_or_default());
                    show(ui, &result.dismissed);
                });
            }
        });
        if let Some((claim, (source, path))) = code {
            self.turn_to(ui, Section::Diff);
            if let Some(look) = &mut self.look {
                look.jump = Some(claim);
            }
            self.app.show_file(Some(source), Some(path));
        }
    }
}

/// A part that is one long text.
fn part<T>(ui: &mut Ui, id: &str, load: &Load<T>, show: impl FnOnce(&mut Ui, &T)) {
    if let Some(note) = load.note() {
        Tone::Careful.show(ui, note);
    }
    if let Some(value) = &load.value {
        pane(ui, id, |ui| show(ui, value));
    }
}

fn overview(ui: &mut Ui, review: &Review) {
    for (name, value) in review.facts() {
        ui.horizontal_wrapped(|ui| {
            Tone::Weak.show(ui, name);
            ui.label(value);
        });
    }
    for (title, items) in review.result.iter().flat_map(ReviewResult::trust) {
        ui.add_space(8.0);
        ui.strong(title);
        for item in items {
            ui.label(format!("\u{2022} {item}"));
        }
    }
}

/// Shows a claim. Returns the source and path of the code that the person wants to see.
fn card(ui: &mut Ui, claim: &Finding, fresh: &mut bool) -> Option<(Text, Text)> {
    let mut wanted = None;
    Frame::group(ui.style()).show(ui, |ui| {
        ui.set_width(ui.available_width());
        let severity = claim.severity.as_str().to_uppercase();
        let colour = Tone::from(claim.severity).colour(ui);
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new(severity).color(colour).strong());
            ui.label(RichText::new(claim.title.line()).strong());
        });
        Tone::Weak.show(ui, claim.about());
        ui.label(claim.explanation.as_str().trim_end());
        for evidence in &claim.evidence {
            ui.horizontal_wrapped(|ui| {
                Tone::Weak.show(ui, evidence.role.as_str());
                let place = look::link(ui.link(evidence.about()));
                look::first(fresh, &place);
                if place.clicked() {
                    wanted = Some((evidence.source.clone(), evidence.path.clone()));
                }
            });
        }
        if !claim.rollout.is_empty() {
            ui.label(format!("Shows up when deployed {}", claim.rollouts()));
        }
        if !claim.how_to_verify.is_empty() {
            ui.label(format!("To check: {}", claim.how_to_verify.line()));
        }
        for assessment in &claim.assessments {
            Tone::Weak.show(ui, assessment.about());
        }
    });
    wanted
}

fn context(ui: &mut Ui, report: &ContextReport) {
    if report.facts.is_empty() && report.gaps.is_empty() {
        ui.label(NO_CONTEXT);
    }
    if !report.gaps.is_empty() {
        ui.strong("Gaps: context that could not be read");
        for gap in &report.gaps {
            Tone::Careful.show(ui, format!("\u{2022} {}", gap.line()));
        }
        ui.add_space(8.0);
    }
    for fact in &report.facts {
        Frame::group(ui.style()).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal_wrapped(|ui| {
                ui.strong(fact.title.line());
                Tone::Weak.show(ui, fact.origin());
            });
            for detail in fact.details() {
                ui.label(detail);
            }
            if let Some(text) = &fact.text {
                ui.monospace(text.as_str().trim_end());
            }
            Tone::Weak.show(ui, format!("seen {}", when(fact.observed_at)));
        });
    }
}

fn usage(ui: &mut Ui, report: &UsageReport) {
    if report.totals.is_empty() {
        ui.label(NO_USAGE);
        return;
    }
    for total in &report.totals {
        ui.strong(total.name());
        ui.label(total.tokens());
        ui.label(format!("estimate: {}", total.cost()));
        ui.add_space(4.0);
    }
    if let Some(unreported) = report.unreported() {
        Tone::Careful.show(ui, unreported);
    }
    ui.separator();
    for call in &report.calls {
        ui.label(call.about());
    }
    ui.add_space(4.0);
    Tone::Weak.show(ui, ESTIMATES);
}
