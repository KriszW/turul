//! One question of a conversation, what was looked up for it, and its answer.

use std::collections::{BTreeSet, HashMap};
use std::fmt::Write as _;

use eframe::egui;
use egui::text::{LayoutJob, TextWrapping};
use egui::{
    Align, Align2, Color32, CornerRadius, FontId, Frame, Id, Label, Layout, Margin, Rect, Response,
    Sense, Stroke, StrokeKind, TextStyle, Ui, WidgetInfo, WidgetType, pos2, vec2,
};
use turul_sdk::Text;
use turul_sdk::app::{App, Open, Section};
use turul_sdk::describe::{GAPS, NOT_KNOWN, count, lasted, wanted, when};
use turul_sdk::models::{Answer, Citation, JobState, LookedUp, Question, QuestionSummary};
use turul_sdk::requests::NewLookup;
use uuid::Uuid;

use crate::kit::{
    self, Kind, Press, area, block, callout, caption, cut, icon, link, one_line, paint_icon, ring,
    spinner,
};
use crate::theme::{LINE, Tone, medium, palette};
use crate::{Act, icons, rich};

/// Something that can be folded away.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Fold {
    /// The whole text of a long question.
    Asked(Uuid),
    /// What was looked up for a question.
    Steps(Uuid),
    /// All sources of an answer.
    Sources(Uuid),
}

/// What the person has folded or unfolded.
pub type Folds = HashMap<Fold, bool>;

/// How many sources an answer shows at first.
const SOURCES: usize = 6;
/// How many lines of a question are shown at first.
const LINES: usize = 14;

const NOT_ANSWERED: &str = "What was found does not answer this.";

pub struct Turn<'a> {
    pub app: &'a App,
    pub folds: &'a Folds,
    pub id: Uuid,
    /// What the list of the conversation says about it.
    pub row: Option<&'a QuestionSummary>,
    /// The question above this one.
    pub above: Option<Uuid>,
    pub is_last: bool,
    /// Whether what was looked up stays unfolded.
    pub keeps_steps: bool,
}

impl Turn<'_> {
    pub fn show(&self, ui: &mut Ui, acts: &mut Vec<Act>) {
        let open = self.app.opened(self.id);
        let question = open.and_then(|open| open.question.value.as_ref());
        self.asked(ui, question, acts);
        ui.add_space(12.0);
        let (Some(open), Some(question)) = (open, question) else {
            return not_here(ui, open, acts);
        };
        if let Some(note) = open.question.error.as_ref().and(open.question.note()) {
            Tone::Careful.show(ui, note);
        }
        block(ui, "steps", |ui| self.steps(ui, open, question, acts));
        block(ui, "answer", |ui| match &question.answer {
            Some(answer) => self.answer(ui, open, question, answer, acts),
            None if open.is_running() => {}
            None => self.no_answer(ui, question, acts),
        });
    }

    fn is_unfolded(&self, fold: Fold, usually: bool) -> bool {
        self.folds.get(&fold).copied().unwrap_or(usually)
    }

    // --- the question -----------------------------------------------------------------

    fn asked(&self, ui: &mut Ui, question: Option<&Question>, acts: &mut Vec<Act>) {
        let title = self.row.map(QuestionSummary::heading).unwrap_or_default();
        let text = question.map_or_else(|| title.clone(), Question::asked);
        let follows = question.and_then(|question| question.request.follows);
        if let Some(before) = follows.filter(|before| self.above.is_some_and(|id| id != *before)) {
            let heading = heading(self.app, before);
            to_the_right(ui, 16.0, |ui| {
                let line = format!("Goes on from: {heading}");
                Tone::Weak.small(ui, line);
                icon(ui, icons::REPLY, 13.0, Tone::Weak);
            });
        }
        let unfolded = self.is_unfolded(Fold::Asked(self.id), false);
        let is_long = bubble(ui, text.trim(), if unfolded { usize::MAX } else { LINES });
        let along = question.map_or(&[][..], |question| &question.request.lookups);
        if !along.is_empty() {
            ui.with_layout(
                Layout::right_to_left(Align::Min).with_main_wrap(true),
                |ui| {
                    for lookup in along {
                        let lookup = NewLookup::from(lookup);
                        let sign = icons::tool(lookup.tool);
                        tag(ui, sign, &wanted(&lookup), Tone::Soft);
                    }
                },
            );
        }
        to_the_right(ui, 24.0, |ui| {
            ui.spacing_mut().item_spacing.x = 2.0;
            let name = question.map_or(title, |question| question.summary().heading());
            if let Some(open) = self.app.opened(self.id)
                && open.can_follow()
                && Press::icon(icons::EDIT, "Change this question and ask again")
                    .named(format!("Change {name}"))
                    .tone(Tone::Weak)
                    .small()
                    .clicked(ui)
            {
                acts.push(Act::Change(self.id));
            }
            if question.is_some_and(|question| !question.withheld)
                && Press::icon(icons::COPY, "Copy this question")
                    .named(format!("Copy {name}"))
                    .tone(Tone::Weak)
                    .small()
                    .clicked(ui)
            {
                acts.push(Act::Copy(text.clone(), "The question"));
            }
            if is_long || unfolded {
                let name = if unfolded {
                    "Show less"
                } else {
                    "Show all of it"
                };
                if Press::new(name).small().tone(Tone::Weak).clicked(ui) {
                    acts.push(Act::Fold(Fold::Asked(self.id), !unfolded));
                }
            }
            if let Some(row) = self.row {
                ui.add_space(4.0);
                Tone::Weak.small(ui, when(row.created_at));
            }
        });
    }

    // --- what was looked up -----------------------------------------------------------

    fn steps(&self, ui: &mut Ui, open: &Open, question: &Question, acts: &mut Vec<Act>) {
        let is_running = open.is_running();
        let steps = &question.looked_up;
        if !is_running && steps.is_empty() {
            return;
        }
        let fold = Fold::Steps(self.id);
        let unfolded = self.is_unfolded(fold, is_running || self.keeps_steps);
        let title = if is_running {
            doing_now(question)
        } else {
            looked_at(question)
        };
        ui.horizontal(|ui| {
            ui.spacing_mut().item_spacing.x = 6.0;
            if is_running {
                spinner(ui, 16.0);
            }
            if steps.is_empty() {
                Tone::Soft.show(ui, title);
                return;
            }
            let sign = if unfolded { icons::DOWN } else { icons::RIGHT };
            let head = Press::new(&title).with(sign).small().tone(Tone::Weak);
            if head.clicked(ui) {
                acts.push(Act::Fold(fold, !unfolded));
            }
        });
        if unfolded && !steps.is_empty() {
            ui.add_space(4.0);
            for (index, step) in steps.iter().enumerate() {
                block(ui, index, |ui| {
                    self.step(ui, open, step, index + 1 == steps.len(), acts);
                });
            }
        }
        ui.add_space(12.0);
    }

    fn step(&self, ui: &mut Ui, open: &Open, step: &LookedUp, is_last: bool, acts: &mut Vec<Act>) {
        let (verb, what) = step.doing();
        let what = open.read(&what);
        let shown = ui.horizontal_top(|ui| {
            ui.add_space(8.0);
            let (rect, _) = ui.allocate_exact_size(vec2(16.0, LINE), Sense::hover());
            if step.done {
                let sign = icons::tool(step.tool);
                let colour = palette(ui).weak;
                paint_icon(ui, rect.center(), sign, 14.0, colour);
            } else {
                let place = Rect::from_center_size(rect.center(), vec2(14.0, 14.0));
                kit::paint_spinner(ui, place);
            }
            ui.add_space(4.0);
            ui.vertical(|ui| {
                ui.spacing_mut().interact_size.y = LINE;
                ui.horizontal_wrapped(|ui| {
                    ui.spacing_mut().item_spacing = vec2(6.0, 0.0);
                    let mut job = LayoutJob::default();
                    let body = FontId::new(13.5, medium());
                    let palette = palette(ui);
                    let mut add = |text: &str, font: &FontId, colour| {
                        let mut format = egui::TextFormat::simple(font.clone(), colour);
                        format.line_height = Some(LINE);
                        job.append(text, 0.0, format);
                    };
                    let light = FontId::proportional(13.5);
                    add(verb, &body, palette.soft);
                    add(" ", &light, palette.soft);
                    add(&what, &light, palette.text);
                    match step.outcome() {
                        Some(outcome) => add(&format!("  {outcome}"), &light, palette.weak),
                        None => add("\u{2026}", &light, palette.weak),
                    }
                    ui.add(Label::new(job).wrap());
                    for id in &step.found {
                        self.cite(ui, open, id, acts);
                    }
                });
                for gap in &step.gaps {
                    Tone::Careful.small(ui, open.read(&gap.line()));
                    ui.add_space(4.0);
                }
            });
            rect
        });
        if !is_last {
            let x = shown.inner.center().x;
            let from = shown.inner.bottom();
            let to = shown.response.rect.bottom() + ui.spacing().item_spacing.y + 2.0;
            let line = Stroke::new(1.0, palette(ui).line);
            ui.painter().vline(x, from..=to, line);
        }
    }

    // --- the answer -------------------------------------------------------------------

    fn answer(
        &self,
        ui: &mut Ui,
        open: &Open,
        question: &Question,
        answer: &Answer,
        acts: &mut Vec<Act>,
    ) {
        if let Some(note) = open.names_note() {
            Tone::Careful.show(ui, note);
        } else if open.tokens {
            let note = "This is what the model wrote. It never sees the names.";
            Tone::Weak.show(ui, note);
        }
        for (index, statement) in answer.statements.iter().enumerate() {
            let text = open.read(statement.text.as_str().trim());
            block(ui, ("statement", index), |ui| {
                rich::show(ui, &text, |ui| {
                    for id in &statement.evidence {
                        self.cite(ui, open, id, acts);
                    }
                });
            });
            ui.add_space(6.0);
        }
        let missing = answer.missing.as_str().trim();
        let is_empty = answer.statements.is_empty();
        if is_empty || !missing.is_empty() {
            let title = if is_empty { NOT_ANSWERED } else { NOT_KNOWN };
            callout(ui, Tone::Careful, icons::UNKNOWN, |ui| {
                kit::title(ui, title);
                if !missing.is_empty() {
                    rich::show(ui, &open.read(missing), |_| {});
                }
            });
            ui.add_space(4.0);
        }
        if !answer.gaps.is_empty() {
            callout(ui, Tone::Careful, icons::WARNING, |ui| {
                gaps(ui, &answer.gaps, |gap| open.read(gap));
            });
            ui.add_space(4.0);
        }
        if !answer.citations.is_empty() {
            block(ui, "sources", |ui| self.sources(ui, open, answer, acts));
        }
        self.foot(ui, open, question, answer, acts);
    }

    /// A sign after a statement that leads to what it is based on.
    fn cite(&self, ui: &mut Ui, open: &Open, id: &Text, acts: &mut Vec<Act>) {
        let short = id.line();
        let citations = open.answer().map_or(&[][..], |answer| &answer.citations);
        let about = citations.iter().find(|one| one.id == *id);
        let about = about.map(|one| open.read(&one.about()));
        let name = match &about {
            Some(about) => format!("source {short}: {about}"),
            None => format!("source {short}"),
        };
        let sign = chip(ui, &short, &name, open.answer().is_some());
        let sign = match about {
            Some(about) => sign.on_hover_text(about),
            None => sign,
        };
        if sign.clicked() {
            acts.push(Act::Evidence(self.id, id.clone()));
        }
    }

    fn sources(&self, ui: &mut Ui, open: &Open, answer: &Answer, acts: &mut Vec<Act>) {
        let fold = Fold::Sources(self.id);
        let all = answer.citations.len();
        let most = if all <= SOURCES || self.is_unfolded(fold, false) {
            all
        } else {
            SOURCES - 1
        };
        ui.add_space(4.0);
        caption(ui, "Sources");
        let width = ui.available_width();
        let columns = if width >= 560.0 { 2 } else { 1 };
        let gap = 8.0;
        let each = if columns == 2 {
            ((width - gap) / 2.0).floor()
        } else {
            width
        };
        for (row, citations) in answer.citations[..most].chunks(columns).enumerate() {
            let (line, _) = ui.allocate_exact_size(vec2(width, 52.0), Sense::hover());
            let mut left = line.left();
            for (at, citation) in citations.iter().enumerate() {
                let rect = Rect::from_min_size(pos2(left, line.top()), vec2(each, 52.0));
                let id = Id::new(("source", self.id, row * columns + at));
                if source(ui, id, rect, open, citation).clicked() {
                    acts.push(Act::Evidence(self.id, citation.id.clone()));
                }
                left += each + gap;
            }
        }
        if most < all {
            let name = format!("All {all} sources");
            if Press::new(&name)
                .small()
                .kind(Kind::Outline)
                .with(icons::DOWN)
                .clicked(ui)
            {
                acts.push(Act::Fold(fold, true));
            }
        }
    }

    fn foot(
        &self,
        ui: &mut Ui,
        open: &Open,
        question: &Question,
        answer: &Answer,
        acts: &mut Vec<Act>,
    ) {
        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.spacing_mut().item_spacing.x = 2.0;
            let title = question.title.line();
            let button = |sign, tip: &str| Press::icon(sign, tip).small().about(&title);
            if button(icons::COPY, "Copy the answer").clicked(ui) {
                acts.push(Act::Copy(written(open, answer), "The answer"));
            }
            if button(icons::RETRY, "Ask again").clicked(ui) {
                acts.push(Act::Retry(self.id));
            }
            if !self.is_last && button(icons::REPLY, "Go on from here").clicked(ui) {
                acts.push(Act::ReplyFrom(self.id));
            }
            if Press::new("Details")
                .with(icons::LAYERS)
                .about(&title)
                .tip("What the model was shown, what was sent, and what it cost")
                .small()
                .clicked(ui)
            {
                acts.push(Act::Details(self.id, Section::Shown));
            }
        });
        for remark in answer.remarks() {
            Tone::Weak.small(ui, remark);
        }
    }

    fn no_answer(&self, ui: &mut Ui, question: &Question, acts: &mut Vec<Act>) {
        let Some(reason) = question.no_answer() else {
            return;
        };
        let (tone, sign) = match question.state {
            _ if question.withheld => (Tone::Careful, icons::LOCK),
            JobState::Failed | JobState::Interrupted => (Tone::Bad, icons::FAILED),
            _ => (Tone::Careful, icons::INFO),
        };
        callout(ui, tone, sign, |ui| {
            Tone::Plain.show(ui, reason);
            if question.withheld {
                return;
            }
            ui.add_space(4.0);
            ui.horizontal_wrapped(|ui| {
                let title = question.title.line();
                let again = Press::new("Ask again").with(icons::RETRY).about(&title);
                if again.kind(Kind::Outline).small().clicked(ui) {
                    acts.push(Act::Retry(self.id));
                }
                let details = Press::new("Details").with(icons::LAYERS).about(&title);
                if details.small().clicked(ui) {
                    acts.push(Act::Details(self.id, Section::Usage));
                }
            });
        });
    }
}

/// The words that name a question of the open conversation.
pub fn heading(app: &App, id: Uuid) -> String {
    let thread = app
        .open
        .as_ref()
        .and_then(|open| open.thread.value.as_ref());
    let row = thread.into_iter().flatten().find(|row| row.id == id);
    row.map_or_else(|| "an earlier question".into(), QuestionSummary::heading)
}

/// A question that has not arrived, or that cannot be read.
fn not_here(ui: &mut Ui, open: Option<&Open>, acts: &mut Vec<Act>) {
    let error = open.and_then(|open| open.question.error.as_ref());
    let Some(error) = error else {
        return skeleton(ui);
    };
    callout(ui, Tone::Bad, icons::ALERT, |ui| {
        Tone::Plain.show(ui, error.sentence());
        let again = Press::new("Try again").with(icons::REFRESH);
        if again.kind(Kind::Outline).small().clicked(ui) {
            acts.push(Act::Refresh);
        }
    });
}

/// Bars where a text is going to be.
pub fn skeleton(ui: &mut Ui) {
    let colour = palette(ui).hover;
    let name = ui.allocate_response(vec2(0.0, 0.0), Sense::hover());
    name.widget_info(|| WidgetInfo::labeled(WidgetType::Label, true, "Loading\u{2026}"));
    for share in [0.92, 0.98, 0.6] {
        let width = ui.available_width() * share;
        let (rect, _) = ui.allocate_exact_size(vec2(width, 12.0), Sense::hover());
        ui.painter().rect_filled(rect, 6, colour);
        ui.add_space(5.0);
    }
}

/// What a question that is still running is doing.
fn doing_now(question: &Question) -> String {
    let progress = question.progress.line();
    match question.state {
        JobState::Queued => "Waiting to start\u{2026}".into(),
        _ if question.looked_up.iter().any(|step| !step.done) => "Looking things up\u{2026}".into(),
        _ if progress.is_empty() || question.looked_up.is_empty() => "Thinking\u{2026}".into(),
        _ => format!("{progress}\u{2026}"),
    }
}

/// `Looked at 3 things in 12 s`
fn looked_at(question: &Question) -> String {
    let found = question.looked_up.iter().flat_map(|step| &step.found);
    let found: BTreeSet<_> = found.collect();
    let what = match found.len() as u64 {
        0 => format!(
            "Looked {} and found nothing",
            count(question.looked_up.len() as u64, "time")
        ),
        found => format!("Looked at {}", count(found, "thing")),
    };
    match question.finished_at {
        Some(end) if end.duration_since(question.created_at).as_millis() >= 1000 => {
            format!("{what} in {}", lasted(question.created_at, end))
        }
        _ => what,
    }
}

/// An answer as a text that can go into a mail or a ticket.
pub fn written(open: &Open, answer: &Answer) -> String {
    let mut text = String::new();
    for statement in &answer.statements {
        let ids: Vec<_> = statement.evidence.iter().map(Text::line).collect();
        let _ = write!(text, "{}", open.read(statement.text.as_str().trim()));
        if !ids.is_empty() {
            let _ = write!(text, " [{}]", ids.join(", "));
        }
        text.push_str("\n\n");
    }
    if answer.statements.is_empty() {
        let _ = writeln!(text, "{NOT_ANSWERED}\n");
    }
    let missing = answer.missing.as_str().trim();
    if !missing.is_empty() {
        let _ = writeln!(text, "{NOT_KNOWN}: {}\n", open.read(missing));
    }
    let gaps = answer.gaps.iter().map(|gap| open.read(&gap.line()));
    let sources = answer.citations.iter();
    let sources = sources.map(|one| format!("[{}] {}", one.id.line(), open.read(&one.about())));
    for (title, lines) in [
        (GAPS, gaps.collect::<Vec<_>>()),
        ("Sources", sources.collect()),
    ] {
        if !lines.is_empty() {
            let _ = writeln!(text, "{title}\n{}\n", lines.join("\n"));
        }
    }
    text.truncate(text.trim_end().len());
    text
}

/// What could not be read or found.
pub fn gaps(ui: &mut Ui, gaps: &[Text], read: impl Fn(&str) -> String) {
    kit::title(ui, GAPS);
    for gap in gaps {
        Tone::Plain.show(ui, read(&gap.line()));
    }
}

// --- drawing ---------------------------------------------------------------------------

/// A line whose controls stand at its right end, the last one first.
fn to_the_right(ui: &mut Ui, height: f32, add: impl FnOnce(&mut Ui)) {
    let size = vec2(ui.available_width(), height);
    let layout = Layout::right_to_left(Align::Center);
    ui.allocate_ui_with_layout(size, layout, add);
}

/// Shows what a person asked. Returns whether some of it was left out.
fn bubble(ui: &mut Ui, text: &str, lines: usize) -> bool {
    let room = ui.available_width();
    let margin = Margin::symmetric(14, 10);
    let most = ((room * 0.85).min(620.0) - 28.0).max(40.0);
    let palette = palette(ui);
    let font = TextStyle::Body.resolve(ui.style());
    let mut job = LayoutJob::simple(text.to_owned(), font, palette.text, most);
    job.wrap = TextWrapping {
        max_width: most,
        max_rows: lines,
        ..TextWrapping::default()
    };
    for section in &mut job.sections {
        section.format.line_height = Some(LINE);
    }
    let galley = ui.painter().layout_job(job);
    let width = galley.size().x.ceil() + 1.0;
    let is_cut = galley.elided;
    ui.horizontal(|ui| {
        ui.add_space((room - width - 28.0).max(0.0));
        let radius = CornerRadius {
            ne: 6,
            ..CornerRadius::same(18)
        };
        Frame::new()
            .fill(palette.bubble)
            .corner_radius(radius)
            .inner_margin(margin)
            .show(ui, |ui| {
                ui.add(Label::new(galley));
            });
    });
    is_cut
}

/// A few words with an icon in front.
pub fn tag(ui: &mut Ui, sign: char, text: &str, tone: Tone) -> Response {
    let palette = palette(ui);
    let colour = tone.colour(ui);
    let most = (ui.max_rect().width() - 40.0).clamp(40.0, 420.0);
    let words = one_line(ui, text, FontId::proportional(12.5), colour, most);
    let size = vec2(words.size().x + 36.0, 26.0);
    let (rect, response) = ui.allocate_exact_size(size, Sense::hover());
    response.widget_info(|| WidgetInfo::labeled(WidgetType::Label, true, text));
    let line = Stroke::new(1.0, palette.line);
    let ground = Color32::TRANSPARENT;
    ui.painter().rect(rect, 8, ground, line, StrokeKind::Inside);
    paint_icon(
        ui,
        pos2(rect.left() + 15.0, rect.center().y),
        sign,
        13.0,
        colour,
    );
    let at = pos2(rect.left() + 27.0, rect.center().y);
    let at = Align2::LEFT_CENTER.anchor_size(at, words.size());
    ui.painter().galley(at.min, words, colour);
    response
}

/// The ID of something that was found, small enough to stand in a text.
fn chip(ui: &mut Ui, text: &str, name: &str, opens: bool) -> Response {
    let palette = palette(ui);
    let words = one_line(ui, text, FontId::new(11.0, medium()), palette.soft, 60.0);
    let size = vec2((words.size().x + 10.0).round(), 18.0);
    let sense = if opens {
        Sense::click()
    } else {
        Sense::hover()
    };
    let (rect, response) = ui.allocate_exact_size(size, sense);
    // The letters around it stand a little above the middle of their line.
    let rect = rect.translate(vec2(0.0, -2.0));
    let kind = if opens {
        WidgetType::Link
    } else {
        WidgetType::Label
    };
    response.widget_info(|| WidgetInfo::labeled(kind, true, name));
    let response = link(response);
    let is_near = opens && response.hovered();
    let (fill, colour) = if is_near {
        (palette.accent, palette.on_accent)
    } else {
        (palette.hover, palette.soft)
    };
    ui.painter().rect_filled(rect, 5, fill);
    ring(ui, &response, 5);
    let at = Align2::CENTER_CENTER.anchor_size(rect.center(), words.size());
    ui.painter()
        .galley_with_override_text_color(at.min, words, colour);
    if opens {
        response.on_hover_cursor(egui::CursorIcon::PointingHand)
    } else {
        response
    }
}

/// The first part of a commit's ID says enough where it stands among other words.
fn brief(place: &str) -> String {
    let is_id = |word: &str| word.len() == 40 && word.bytes().all(|byte| byte.is_ascii_hexdigit());
    let words = place.split(' ');
    let words = words.map(|word| if is_id(word) { &word[..10] } else { word });
    words.collect::<Vec<_>>().join(" ")
}

/// A source of an answer, large enough to read what it is.
fn source(ui: &mut Ui, id: Id, rect: Rect, open: &Open, citation: &Citation) -> Response {
    let about = open.read(&citation.about());
    let short = citation.id.line();
    let response = area(ui, id, rect, &format!("{short} {about}"));
    if !ui.is_rect_visible(rect) {
        return response;
    }
    let palette = palette(ui);
    let is_near = response.hovered();
    let fill = if is_near {
        palette.hover
    } else {
        palette.raised
    };
    let line = Stroke::new(1.0, palette.line);
    ui.painter().rect(rect, 10, fill, line, StrokeKind::Inside);
    ring(ui, &response, 10);
    let sign = Rect::from_center_size(pos2(rect.left() + 26.0, rect.center().y), vec2(30.0, 30.0));
    let ground = palette.accent.gamma_multiply(0.12);
    ui.painter().rect_filled(sign, 8, ground);
    let kind = citation.kind.line();
    paint_icon(ui, sign.center(), icons::kind(&kind), 15.0, palette.accent);
    let [title, place, source] = [&citation.title, &citation.place, &citation.source];
    let [title, place, source] = [title, place, source].map(Text::line);
    let place = brief(&place);
    let kind = kind.replace('-', " ");
    let (first, mut rest) = if title.is_empty() || place.starts_with(&title) {
        (place, vec![kind, source])
    } else {
        (title, vec![place, source])
    };
    rest.extend(citation.at.map(when));
    let left = sign.right() + 11.0;
    let tail = rect.right() - 12.0;
    let id_font = FontId::new(11.0, medium());
    let mark = one_line(ui, &short, id_font, palette.weak, 60.0);
    let width = tail - left - mark.size().x - 8.0;
    let at = pos2(tail - mark.size().x, rect.top() + 11.0);
    ui.painter().galley(at, mark, palette.weak);
    let font = FontId::new(13.0, medium());
    let first = open.read(&first);
    let line = pos2(left, rect.top() + 18.0);
    cut(ui, line, width, &first, font, palette.text);
    let rest = open.read(&rest.join(" \u{b7} "));
    let line = pos2(left, rect.top() + 36.0);
    let font = FontId::proportional(12.0);
    cut(ui, line, tail - left, &rest, font, palette.weak);
    response
}
