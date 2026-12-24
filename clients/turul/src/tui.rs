use crossterm::event::{self, Event, KeyCode, KeyEventKind, KeyModifiers};
use ratatui::{
    layout::{Constraint, Layout},
    style::Stylize,
    widgets::{Block, Paragraph, Tabs},
};
use std::{io, time::Duration};

use crate::ui::{Page, View};

pub fn run() -> io::Result<()> {
    let mut terminal = ratatui::init();
    let result = interact(&mut terminal);
    ratatui::restore();
    result
}

fn interact(terminal: &mut ratatui::DefaultTerminal) -> io::Result<()> {
    let mut view = View::default();
    let mut field = 0;
    let mut offset = 0u16;
    view.run();
    loop {
        view.poll();
        terminal.draw(|frame| {
            let [tabs, fields, output, help] = Layout::vertical([
                Constraint::Length(1),
                Constraint::Length(3),
                Constraint::Min(1),
                Constraint::Length(1),
            ])
            .areas(frame.area());
            frame.render_widget(
                Tabs::new(Page::ALL.map(Page::name))
                    .select(view.selected)
                    .highlight_style(ratatui::style::Style::new().black().on_cyan()),
                tabs,
            );
            for (i, (label, text)) in view.fields().into_iter().enumerate() {
                let line = format!("{label}: {text}");
                let row = fields.rows().nth(i);
                if let Some(area) = row {
                    let widget = Paragraph::new(line);
                    frame.render_widget(if i == field { widget.cyan() } else { widget }, area);
                }
            }
            let body = Paragraph::new(view.output.as_str())
                .scroll((offset, 0))
                .wrap(ratatui::widgets::Wrap { trim: false })
                .block(Block::bordered().title(" Turul "));
            frame.render_widget(if view.failed { body.red() } else { body }, output);
            frame.render_widget(
                Paragraph::new(
                    "Left/Right: page  Tab: field  Enter: run  Up/Down: scroll  Esc: quit",
                ),
                help,
            );
        })?;
        if !event::poll(Duration::from_millis(120))? {
            continue;
        }
        let Event::Key(key) = event::read()? else {
            continue;
        };
        if key.kind != KeyEventKind::Press {
            continue;
        }
        match key.code {
            KeyCode::Esc => break,
            KeyCode::Char('c') if key.modifiers.contains(KeyModifiers::CONTROL) => break,
            KeyCode::Left | KeyCode::Right => {
                let count = Page::ALL.len();
                view.select(
                    (view.selected
                        + if key.code == KeyCode::Right {
                            1
                        } else {
                            count - 1
                        })
                        % count,
                );
                field = 0;
                offset = 0;
            }
            KeyCode::Tab => field = (field + 1) % view.fields().len().max(1),
            KeyCode::Up => offset = offset.saturating_sub(1),
            KeyCode::Down => offset = offset.saturating_add(1),
            KeyCode::Enter => {
                offset = 0;
                view.run();
            }
            code if !view.busy() => {
                if let Some((_, text)) = view.fields().get_mut(field) {
                    match code {
                        KeyCode::Char(c) if text.len() < 256 => text.push(c),
                        KeyCode::Backspace => {
                            text.pop();
                        }
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }
    Ok(())
}
