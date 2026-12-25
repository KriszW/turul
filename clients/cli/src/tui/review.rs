//! One review: its parts, and the keys that move in them.

use ratatui::Frame;
use ratatui::crossterm::event::{KeyCode, KeyEvent};
use ratatui::layout::{Constraint, Layout, Rect};
use ratatui::style::{Style, Stylize};
use ratatui::text::{Line, Span};
use ratatui::widgets::Paragraph;
use turul_sdk::Text;
use turul_sdk::app::{DEEPEST, Load, Open, Question, Section, USUAL_DEPTH};
use turul_sdk::describe::{count, thousands, when};
use turul_sdk::models::{
    Diff, DiffRow, Finding, GraphNode, GraphView, NodeChange, Review, ReviewResult, RowKind, Side,
    UsageReport,
};
use uuid::Uuid;

use super::draw::{Rows, severity};
use super::text::{fit, part, styled, wrap};
use super::{Place, Ui, motion, moved};
use crate::text as words;

/// Where the person is in the open review.
pub struct Look {
    pub id: Uuid,
    pub section: Section,
    /// The first line of the text or file that is shown.
    scroll: usize,
    /// How many columns of the file are left out on the left.
    sideways: usize,
    /// The finding or graph node that has the focus.
    selected: usize,
    /// The finding whose code should be shown as soon as the file is there.
    jump: Option<Text>,
}

impl Look {
    pub fn new(id: Uuid) -> Self {
        Self {
            id,
            section: Section::Overview,
            scroll: 0,
            sideways: 0,
            selected: 0,
            jump: None,
        }
    }

    fn turn_to(&mut self, section: Section) {
        *self = Self {
            section,
            ..Self::new(self.id)
        };
    }
}

/// Everything the reviewers said, with how much it counts.
fn claims(result: &ReviewResult) -> impl Iterator<Item = (&'static str, &Finding)> {
    let findings = result.findings.iter().map(|finding| ("", finding));
    let signals = result.signals.iter().map(|signal| ("signal", signal));
    let refuted = result.dismissed.iter().map(|claim| ("refuted", claim));
    findings.chain(signals).chain(refuted)
}

/// The place of the file that is shown, or was asked for, among the changed files.
fn file_index(open: &Open, diff: &Diff) -> Option<usize> {
    let asked = open.file.1.as_ref();
    asked
        .and_then(|path| diff.files.iter().position(|file| file.path == *path))
        .or(diff.selected)
}

impl Ui {
    // --- keys -------------------------------------------------------------------------

    pub fn key_in_review(&mut self, key: &KeyEvent) {
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        let at = Section::ALL.iter().position(|s| *s == look.section);
        let at = at.unwrap_or(0);
        let sections = Section::ALL.len();
        match key.code {
            KeyCode::Esc | KeyCode::Char('q') => {
                self.app.close_review();
                self.place = Place::Reviews;
            }
            KeyCode::Tab => look.turn_to(Section::ALL[(at + 1) % sections]),
            KeyCode::BackTab => look.turn_to(Section::ALL[(at + sections - 1) % sections]),
            KeyCode::Char(c @ '1'..='7') => {
                look.turn_to(Section::ALL[c as usize - '1' as usize]);
            }
            KeyCode::Char('?') => self.help = true,
            KeyCode::Char('r') => {
                let section = look.section;
                self.app.refresh_review();
                if open_part(&self.app.open, section) {
                    self.app.refresh(section);
                }
            }
            KeyCode::Char('x') if open.is_running() => {
                let id = open.id;
                self.app.ask(Question::Cancel(id));
            }
            _ => match look.section {
                Section::Findings => self.key_in_findings(key),
                Section::Diff => self.key_in_diff(key),
                Section::Graph => self.key_in_graph(key),
                _ => {
                    if let Some(by) = motion(key, self.page) {
                        look.scroll = look.scroll.saturating_add_signed(by);
                    }
                }
            },
        }
    }

    fn key_in_findings(&mut self, key: &KeyEvent) {
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        let review = open.review.value.as_ref();
        let Some(result) = review.and_then(|review| review.result.as_ref()) else {
            return;
        };
        match key.code {
            KeyCode::Up | KeyCode::Char('k') => {
                look.selected = look.selected.saturating_sub(1);
                look.scroll = 0;
            }
            KeyCode::Down | KeyCode::Char('j') => {
                look.selected = moved(look.selected, 1, claims(result).count());
                look.scroll = 0;
            }
            KeyCode::Enter => {
                let Some((_, finding)) = claims(result).nth(look.selected) else {
                    return;
                };
                let Some(evidence) = finding.evidence.first() else {
                    return;
                };
                let (source, path) = (evidence.source.clone(), evidence.path.clone());
                let jump = finding.fingerprint.clone();
                look.turn_to(Section::Diff);
                look.jump = Some(jump);
                self.app.show_file(Some(source), Some(path));
            }
            _ => {
                if let Some(by) = motion(key, self.page) {
                    look.scroll = look.scroll.saturating_add_signed(by);
                }
            }
        }
    }

    fn key_in_diff(&mut self, key: &KeyEvent) {
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        if let Some(by) = motion(key, self.page) {
            look.scroll = look.scroll.saturating_add_signed(by);
            return;
        }
        let sources = open.review.value.iter().flat_map(|review| &review.pins);
        let sources: Vec<_> = sources.map(|pin| pin.source.clone()).collect();
        if key.code == KeyCode::Char('s') && sources.len() > 1 {
            let diff = open.diff.value.as_ref();
            let shown = open.file.0.as_ref().or(diff.map(|diff| &diff.source));
            let at = sources.iter().position(|source| Some(source) == shown);
            let next = at.map_or(0, |at| (at + 1) % sources.len());
            (look.scroll, look.sideways) = (0, 0);
            self.app.show_file(Some(sources[next].clone()), None);
            return;
        }
        let Some(diff) = &open.diff.value else { return };
        let file = |by: usize| {
            let at = file_index(open, diff)?.min(diff.files.len());
            let next = (at + by).checked_rem(diff.files.len())?;
            let path = diff.files[next].path.clone();
            Some((diff.source.clone(), Some(path)))
        };
        let target = match key.code {
            KeyCode::Left => {
                look.sideways = look.sideways.saturating_sub(8);
                return;
            }
            KeyCode::Right => {
                look.sideways += 8;
                return;
            }
            KeyCode::Char('f') => {
                let marked =
                    |rows: &[DiffRow]| rows.iter().position(|row| !row.findings.is_empty());
                let from = (look.scroll + 1).min(diff.rows.len());
                let next = marked(&diff.rows[from..]).map(|at| at + from);
                if let Some(row) = next.or_else(|| marked(&diff.rows)) {
                    look.scroll = row;
                }
                return;
            }
            KeyCode::Char('n') => file(1),
            KeyCode::Char('p') => file(diff.files.len().saturating_sub(1)),
            _ => None,
        };
        if let Some((source, path)) = target {
            look.scroll = 0;
            look.sideways = 0;
            self.app.show_file(Some(source), path);
        }
    }

    fn key_in_graph(&mut self, key: &KeyEvent) {
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        let nodes = open.graph.value.iter().flat_map(|graph| &graph.nodes);
        if let Some(by) = motion(key, self.page) {
            look.selected = moved(look.selected, by, nodes.count());
            look.scroll = 0;
            return;
        }
        let (focus, depth) = (open.focus.clone(), open.depth.unwrap_or(USUAL_DEPTH));
        let target = match key.code {
            KeyCode::Left => {
                look.scroll = look.scroll.saturating_sub(1);
                return;
            }
            KeyCode::Right => {
                look.scroll += 1;
                return;
            }
            KeyCode::Enter => match nodes.map(|node| &node.id).nth(look.selected) {
                Some(node) => (Some(node.clone()), depth),
                None => return,
            },
            KeyCode::Char('0') | KeyCode::Backspace if focus.is_some() => (None, USUAL_DEPTH),
            KeyCode::Char('+') if focus.is_some() && depth < DEEPEST => (focus, depth + 1),
            KeyCode::Char('-') if focus.is_some() && depth > 1 => (focus, depth - 1),
            _ => return,
        };
        look.selected = 0;
        look.scroll = 0;
        self.app.focus(target.0, Some(target.1));
    }

    // --- drawing ----------------------------------------------------------------------

    pub fn draw_review(&mut self, frame: &mut Frame, area: Rect) {
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        let Some(review) = &open.review.value else {
            let note = open.review.note().unwrap_or_default();
            frame.render_widget(Paragraph::new(note), area);
            return;
        };
        let width = usize::from(area.width);
        let mut outcome = vec![Span::from(review.outcome())];
        if open.review.error.is_some() {
            outcome.push(Span::from("  ").yellow());
            outcome.push(Span::from(open.review.note().unwrap_or_default()).yellow());
        }
        let outcome = wrap(vec![Line::from(outcome)], width);
        let height = outcome.len().min(3) as u16;
        let [title, state, tabs, _, body] = Layout::vertical([
            Constraint::Length(1),
            Constraint::Length(height),
            Constraint::Length(1),
            Constraint::Length(1),
            Constraint::Min(0),
        ])
        .areas(area);
        frame.render_widget(Line::from(fit(&review.heading(), width)).bold(), title);
        frame.render_widget(Paragraph::new(outcome), state);
        frame.render_widget(Line::from(tab_names(look.section)), tabs);

        let missing = review.no_result();
        if let Some(missing) =
            missing.filter(|_| !matches!(look.section, Section::Overview | Section::Usage))
        {
            let lines = wrap(vec![Line::from(missing)], width);
            frame.render_widget(Paragraph::new(lines), body);
            return;
        }
        self.page = usize::from(body.height).max(1);
        match look.section {
            Section::Overview => {
                let coverage = review.result.as_ref().map(words::coverage);
                let text = words::facts(review) + &coverage.unwrap_or_default();
                scrolled(frame, body, styled(&text), &mut look.scroll);
            }
            Section::Findings => {
                if let Some(result) = &review.result {
                    self.page = draw_findings(frame, body, result, look);
                }
            }
            Section::Context => {
                draw_text(frame, body, &open.context, look, |context| {
                    styled(&words::context(context))
                });
            }
            Section::Evidence => draw_text(frame, body, &open.evidence, look, |evidence| {
                let json = serde_json::to_string_pretty(evidence).unwrap_or_default();
                let mut lines = vec![
                    Line::from("Only this may reach a coding agent: no names, paths or source."),
                    Line::default(),
                ];
                lines.extend(json.lines().map(|line| Line::from(line.to_owned())));
                lines
            }),
            Section::Usage => draw_text(frame, body, &open.usage, look, usage),
            Section::Diff => self.page = draw_diff(frame, body, open, review, look),
            Section::Graph => self.page = draw_graph(frame, body, open, look),
        }
    }
}

/// Whether refreshing the review alone would leave this part as it is.
fn open_part(open: &Option<Open>, section: Section) -> bool {
    let has_result = open.as_ref().is_some_and(Open::has_result);
    match section {
        Section::Overview | Section::Findings => false,
        Section::Usage => true,
        _ => has_result,
    }
}

fn tab_names(selected: Section) -> Vec<Span<'static>> {
    let mut tabs = Vec::new();
    for (index, section) in Section::ALL.into_iter().enumerate() {
        let name = format!("{} {}", index + 1, section.title());
        tabs.push(if section == selected {
            Span::from(name).reversed()
        } else {
            Span::from(name)
        });
        tabs.push(Span::from("  "));
    }
    tabs
}

fn scrolled(frame: &mut Frame, area: Rect, lines: Vec<Line<'static>>, scroll: &mut usize) {
    let lines = wrap(lines, area.width.into());
    let height = usize::from(area.height);
    *scroll = (*scroll).min(lines.len().saturating_sub(height));
    let more = lines.len() > *scroll + height;
    let shown: Vec<_> = lines.into_iter().skip(*scroll).take(height).collect();
    frame.render_widget(Paragraph::new(shown), area);
    if more && area.width > 0 && area.height > 0 {
        let corner = Rect::new(area.right() - 1, area.bottom() - 1, 1, 1);
        frame.render_widget(Line::from("\u{2193}").reversed(), corner);
    }
}

/// A part that is one long text.
fn draw_text<T>(
    frame: &mut Frame,
    area: Rect,
    load: &Load<T>,
    look: &mut Look,
    describe: impl FnOnce(&T) -> Vec<Line<'static>>,
) {
    let mut lines = Vec::new();
    if let Some(note) = load.note() {
        lines.push(Line::from(note).yellow());
    }
    if let Some(value) = &load.value {
        lines.extend(describe(value));
    }
    scrolled(frame, area, lines, &mut look.scroll);
}

fn usage(report: &UsageReport) -> Vec<Line<'static>> {
    if report.totals.is_empty() {
        return vec![Line::from("No model was used.")];
    }
    let mut lines = Vec::new();
    for total in &report.totals {
        lines.push(Line::from(format!("{} ({})", total.model.line(), total.sdk.line())).bold());
        lines.push(Line::from(format!(
            "  {}: {} tokens in, {} out; cache: {} read, {} written",
            count(total.calls, "call"),
            thousands(total.input_tokens),
            thousands(total.output_tokens),
            thousands(total.cache_read_tokens),
            thousands(total.cache_write_tokens),
        )));
        if total.calls_without_usage > 0 {
            lines.push(Line::from(format!(
                "  {} did not report tokens, so these numbers are too low",
                count(total.calls_without_usage, "call")
            )));
        }
        lines.push(Line::from(format!("  estimate: {}", total.cost())));
    }
    lines.push(Line::default());
    for call in &report.calls {
        let tokens = |number: Option<u64>| number.map_or_else(|| "?".into(), thousands);
        lines.push(Line::from(format!(
            "{} {} by {}: {}, {} in, {} out",
            when(call.started_at),
            call.phase.line(),
            call.model.line(),
            call.status,
            tokens(call.input_tokens),
            tokens(call.output_tokens),
        )));
    }
    lines.push(Line::default());
    lines.push(Line::from("Estimates are information from the providers, not an invoice.").dim());
    lines
}

// --- findings --------------------------------------------------------------------------

/// Draws the list and the selected claim, and tells how many rows the claim has.
fn draw_findings(frame: &mut Frame, area: Rect, result: &ReviewResult, look: &mut Look) -> usize {
    let width = usize::from(area.width);
    let gaps = result.gaps().len();
    let mut lines = Vec::new();
    if result.findings.is_empty() {
        lines.push(Line::from("There are no findings."));
    }
    if gaps > 0 {
        let gaps = count(gaps as u64, "gap");
        let warning = format!("{gaps} in what was looked at, so there may be more. See Overview.");
        lines.push(Line::from(warning).yellow());
    }
    let lines = wrap(lines, width);
    let all: Vec<_> = claims(result).collect();
    look.selected = look.selected.min(all.len().saturating_sub(1));
    let share = (usize::from(area.height).saturating_sub(lines.len()) / 3).max(1);
    let [top, list, _, detail] = Layout::vertical([
        Constraint::Length(lines.len() as u16),
        Constraint::Length(all.len().min(share) as u16),
        Constraint::Length(1),
        Constraint::Min(0),
    ])
    .areas(area);
    frame.render_widget(Paragraph::new(lines), top);
    let row = |index: usize| {
        let (standing, finding) = all[index];
        let mut line = Line::from(severity(finding.severity));
        if !standing.is_empty() {
            line.push_span(Span::from(format!("{standing}: ")).dim());
        }
        line.push_span(Span::from(finding.title.line()));
        line
    };
    Rows::new(all.len(), look.selected).draw(frame, list, row);
    if let Some((standing, finding)) = all.get(look.selected) {
        let mut text = words::finding(look.selected + 1, finding);
        text = text.trim_start_matches('\n').into();
        match *standing {
            "signal" => text = format!("{}\n{text}", words::SIGNALS),
            "refuted" => text = format!("{}\n{text}", words::REFUTED),
            _ => {}
        }
        scrolled(frame, detail, styled(&text), &mut look.scroll);
    }
    usize::from(detail.height).max(1)
}

// --- the diff --------------------------------------------------------------------------

fn draw_diff(
    frame: &mut Frame,
    area: Rect,
    open: &Open,
    review: &Review,
    look: &mut Look,
) -> usize {
    let width = usize::from(area.width);
    let Some(diff) = &open.diff.value else {
        let note = wrap(
            vec![Line::from(open.diff.note().unwrap_or_default())],
            width,
        );
        frame.render_widget(Paragraph::new(note), area);
        return 1;
    };
    if !open.diff.loading
        && let Some(jump) = look.jump.take()
        && let Some(row) = diff
            .rows
            .iter()
            .position(|row| row.findings.contains(&jump))
    {
        look.scroll = row.saturating_sub(3);
    }

    let mut head = Line::from(diff.source.line()).bold();
    if let Some(at) = file_index(open, diff)
        && let Some(file) = diff.files.get(at)
    {
        let found = match file.findings {
            0 => String::new(),
            number => format!(", {}", count(number, "finding")),
        };
        let place = format!("  file {} of {}: ", at + 1, diff.files.len());
        head.push_span(Span::from(place).not_bold());
        head.push_span(Span::from(format!(
            "{} ({}{found})",
            file.path.line(),
            file.status
        )));
    }
    let mut foot = Vec::new();
    if open.diff.loading {
        foot.push(Line::from("Loading\u{2026}").yellow());
    } else if let Some(note) = open.diff.note() {
        foot.push(Line::from(note).yellow());
    }
    if diff.truncated {
        foot.push(Line::from("The file is longer than what is shown.").yellow());
    }
    if diff.files.is_empty() {
        foot.push(Line::from("Nothing changed here."));
    }
    if let Some(note) = &diff.note {
        foot.push(Line::from(note.line()).dim());
    }
    let mut foot = wrap(foot, width);
    foot.truncate(3);
    let [top, names, body, finding, bottom] = Layout::vertical([
        Constraint::Length(1),
        Constraint::Length(1),
        Constraint::Min(0),
        Constraint::Length(1),
        Constraint::Length(foot.len() as u16),
    ])
    .areas(area);
    frame.render_widget(head, top);
    frame.render_widget(Paragraph::new(foot), bottom);

    let height = usize::from(body.height).max(1);
    look.scroll = look.scroll.min(diff.rows.len().saturating_sub(height));
    let side = Sides::new(diff, width, look.sideways);
    let half = side.width();
    let title = format!(" {}\u{2502}{}", fit("base", half), fit("head", half));
    frame.render_widget(Line::from(title).dim(), names);
    let shown = diff.rows.iter().skip(look.scroll).take(height);
    let lines: Vec<_> = shown.clone().map(|row| side.line(row)).collect();
    frame.render_widget(Paragraph::new(lines), body);

    let result = review.result.as_ref();
    let named = |fingerprint: &Text| {
        let mut all = result.into_iter().flat_map(claims);
        all.find(|(_, claim)| claim.fingerprint == *fingerprint)
    };
    if let Some((standing, claim)) = shown.flat_map(|row| &row.findings).find_map(named) {
        let standing = if standing.is_empty() {
            "finding"
        } else {
            standing
        };
        let line = fit(&format!("* {standing}: {}", claim.title.line()), width);
        frame.render_widget(Line::from(line).bold(), finding);
    }
    height
}

/// How the two sides of a diff share a line.
struct Sides {
    number: usize,
    text: usize,
    skip: usize,
}

impl Sides {
    fn new(diff: &Diff, width: usize, skip: usize) -> Self {
        let lines = diff
            .rows
            .iter()
            .flat_map(|row| [row.base_line, row.head_line]);
        let number = lines.flatten().max().unwrap_or(0).to_string().len().max(3);
        // One column for the mark and one for the line between the sides.
        let text = (width.saturating_sub(2) / 2).saturating_sub(number + 2);
        Self { number, text, skip }
    }

    fn width(&self) -> usize {
        self.number + 2 + self.text
    }

    fn line(&self, row: &DiffRow) -> Line<'static> {
        let (base, head) = match row.kind {
            RowKind::Gap => return Line::from(" \u{22ee}").dim(),
            RowKind::Same => (' ', ' '),
            RowKind::Changed => ('~', '~'),
            RowKind::Added => (' ', '+'),
            RowKind::Removed => ('-', ' '),
        };
        let half = |sign: char, line: Option<u64>, text: &Option<Text>| {
            let number = line.map(|line| line.to_string()).unwrap_or_default();
            let code = text.as_ref().map(Text::code).unwrap_or_default();
            let style = match sign {
                '-' => Style::new().red(),
                '+' => Style::new().green(),
                '~' => Style::new().yellow(),
                _ => Style::new(),
            };
            let shown = part(&code, self.skip, self.text);
            Span::styled(
                format!("{number:>width$} {sign}{shown}", width = self.number),
                style,
            )
        };
        let mark = if row.findings.is_empty() {
            Span::from(" ")
        } else {
            Span::from("*").bold()
        };
        Line::from(vec![
            mark,
            half(base, row.base_line, &row.base_text),
            Span::from("\u{2502}").dim(),
            half(head, row.head_line, &row.head_text),
        ])
    }
}

// --- the graph -------------------------------------------------------------------------

fn draw_graph(frame: &mut Frame, area: Rect, open: &Open, look: &mut Look) -> usize {
    let width = usize::from(area.width);
    let Some(graph) = &open.graph.value else {
        let note = wrap(
            vec![Line::from(open.graph.note().unwrap_or_default())],
            width,
        );
        frame.render_widget(Paragraph::new(note), area);
        return 1;
    };
    let mut head = Vec::new();
    if open.graph.loading {
        head.push(Line::from("Loading\u{2026}").yellow());
    } else if let Some(note) = open.graph.note() {
        head.push(Line::from(note).yellow());
    }
    if graph.nodes.is_empty() {
        head.push(Line::from("This change is related to nothing Turul knows."));
    }
    if graph.truncated {
        let more = "There is more than what is shown. Press Enter to look around one node.";
        head.push(Line::from(more).yellow());
    }
    let nodes = count(graph.nodes.len() as u64, "node");
    let around = match &open.focus {
        Some(_) => {
            let steps = count(open.depth.unwrap_or(USUAL_DEPTH).into(), "step");
            format!(" within {steps} of one node; 0 shows all again")
        }
        None => String::new(),
    };
    let kept = when(graph.expires_at);
    head.push(Line::from(format!("{nodes}{around}; kept until {kept}")).dim());
    let head = wrap(head, width);
    let [top, body] =
        Layout::vertical([Constraint::Length(head.len() as u16), Constraint::Min(0)]).areas(area);
    frame.render_widget(Paragraph::new(head), top);
    let [list, _, detail] = Layout::horizontal([
        Constraint::Percentage(48),
        Constraint::Length(2),
        Constraint::Min(0),
    ])
    .areas(body);
    look.selected = look.selected.min(graph.nodes.len().saturating_sub(1));
    let row = |index: usize| {
        let node = &graph.nodes[index];
        Line::from(vec![
            Span::styled(format!("{} ", sign(node)), colour(node)),
            Span::from(format!("{} ", node.name.line())),
            Span::from(node.kind.line()).dim(),
        ])
    };
    Rows::new(graph.nodes.len(), look.selected).draw(frame, list, row);
    if let Some(node) = graph.nodes.get(look.selected) {
        scrolled(frame, detail, describe_node(graph, node), &mut look.scroll);
    }
    usize::from(list.height).max(1)
}

fn sign(node: &GraphNode) -> char {
    match node.change {
        NodeChange::Added => '+',
        NodeChange::Removed => '-',
        NodeChange::Changed => '~',
        NodeChange::Unchanged => ' ',
    }
}

fn colour(node: &GraphNode) -> Style {
    match node.change {
        NodeChange::Added => Style::new().green(),
        NodeChange::Removed => Style::new().red(),
        NodeChange::Changed => Style::new().yellow(),
        NodeChange::Unchanged => Style::new(),
    }
}

fn describe_node(graph: &GraphView, node: &GraphNode) -> Vec<Line<'static>> {
    let side = match node.side {
        Side::Base => ", before the change",
        Side::Head => "",
    };
    let mut lines = vec![
        Line::from(node.name.line()).bold(),
        Line::from(format!(
            "{} in {}{side}",
            node.kind.line(),
            node.source.line()
        )),
        Line::from(format!("{}:{}", node.path.line(), node.line)),
        Line::from(node.change.to_string()),
    ];
    let named = |id: &Text| {
        let node = graph.nodes.iter().find(|node| node.id == *id);
        node.map_or_else(|| "something not shown".into(), |node| node.name.line())
    };
    let into = graph.edges.iter().filter(|edge| edge.target == node.id);
    let from = graph.edges.iter().filter(|edge| edge.origin == node.id);
    let into: Vec<_> = into.map(|edge| (&edge.origin, edge)).collect();
    let from: Vec<_> = from.map(|edge| (&edge.target, edge)).collect();
    for (title, edges) in [("Points here", into), ("Points to", from)] {
        if edges.is_empty() {
            continue;
        }
        lines.push(Line::default());
        lines.push(Line::from(title).bold());
        for (other, edge) in edges {
            lines.push(Line::from(vec![
                Span::from(format!("- {} ", named(other))),
                Span::from(format!("{} ({})", edge.kind.line(), edge.resolution)).dim(),
            ]));
        }
    }
    lines
}
