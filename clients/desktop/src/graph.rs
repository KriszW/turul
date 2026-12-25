//! The relationship graph around a change.

use std::collections::{BTreeMap, HashMap, VecDeque};

use eframe::egui;
use egui::epaint::CubicBezierShape;
use egui::{
    Color32, EventFilter, Id, Key, Panel, PointerButton, Pos2, Rect, Response, ScrollArea, Sense,
    Stroke, StrokeKind, Ui, Vec2, WidgetInfo, WidgetType, pos2, vec2,
};
use turul_sdk::Text;
use turul_sdk::app::USUAL_DEPTH;
use turul_sdk::describe::{NO_GRAPH, count, when};
use turul_sdk::models::{GraphNode, GraphView, NodeChange};

use crate::Window;
use crate::look::{self, Tone, cut, pane, pressed};

const NODE: Vec2 = vec2(190.0, 42.0);
const GAP: Vec2 = vec2(70.0, 14.0);
const MARGIN: f32 = 12.0;

/// What a person does to the graph.
enum Turn {
    Centre(Text),
    All,
    Depth(i8),
    Select(Text),
}

impl Window {
    pub fn graph(&mut self, ui: &mut Ui) {
        let (Some(open), Some(look)) = (&self.app.open, &mut self.look) else {
            return;
        };
        let mut turn = None;
        if !ui.ctx().text_edit_focused() {
            for (key, wanted) in [
                (Key::Num0, Turn::All),
                (Key::Backspace, Turn::All),
                (Key::Plus, Turn::Depth(1)),
                (Key::Equals, Turn::Depth(1)),
                (Key::Minus, Turn::Depth(-1)),
            ] {
                if pressed(ui, key) {
                    turn = Some(wanted);
                }
            }
        }
        if let Some(note) = open.graph.note() {
            Tone::Careful.show(ui, note);
        } else if open.graph.loading {
            Tone::Busy.show(ui, "Loading\u{2026}");
        }
        let Some(graph) = &open.graph.value else {
            return;
        };
        if graph.nodes.is_empty() {
            ui.label(NO_GRAPH);
        }
        if graph.truncated {
            Tone::Careful.show(
                ui,
                "There is more than what is shown. Centre on one node to look around it.",
            );
        }
        ui.horizontal_wrapped(|ui| {
            let nodes = count(graph.nodes.len() as u64, "node");
            let kept = when(graph.expires_at);
            if open.focus.is_some() {
                let steps = count(open.depth.unwrap_or(USUAL_DEPTH).into(), "step");
                ui.label(format!("{nodes} within {steps} of one node"));
                if ui.button("Show all").clicked() {
                    turn = Some(Turn::All);
                }
                if ui.button("Further").clicked() {
                    turn = Some(Turn::Depth(1));
                }
                if ui.button("Closer").clicked() {
                    turn = Some(Turn::Depth(-1));
                }
            } else {
                ui.label(nodes);
            }
            Tone::Weak.show(ui, format!("kept until {kept}"));
        });
        let selected = look
            .node
            .as_ref()
            .and_then(|id| graph.nodes.iter().find(|node| node.id == *id));
        if let Some(node) = selected {
            let mut details = |ui: &mut Ui| {
                pane(ui, "node", |ui| {
                    if let Some(wanted) = describe(ui, graph, node) {
                        turn = Some(wanted);
                    }
                });
            };
            if ui.available_width() >= 700.0 {
                let panel = Panel::right("details").resizable(true).default_size(260.0);
                panel.show(ui, |ui| details(ui));
            } else {
                let height = ui.available_height() * 0.4;
                let panel = Panel::bottom("details").exact_size(height);
                panel.show(ui, |ui| details(ui));
            }
        }
        let shown = draw(ui, graph, open.focus.as_ref(), selected, &mut self.fresh);
        match shown.or(turn) {
            Some(Turn::Centre(node)) => {
                let depth = open.depth.unwrap_or(USUAL_DEPTH);
                look.node = Some(node.clone());
                self.app.focus(Some(node), Some(depth));
            }
            Some(Turn::All) if open.focus.is_some() => self.app.focus(None, None),
            Some(Turn::Depth(by)) => {
                self.app.turn_depth(by);
            }
            Some(Turn::Select(node)) => look.node = Some(node),
            Some(Turn::All) | None => {}
        }
    }
}

/// Says what a node is and what it is connected to.
fn describe(ui: &mut Ui, graph: &GraphView, node: &GraphNode) -> Option<Turn> {
    let mut turn = None;
    ui.strong(node.name.line());
    ui.label(node.about());
    ui.label(node.place());
    Tone::from(node.change).show(ui, node.change.to_string());
    if look::link(ui.button("Centre on this")).clicked() {
        turn = Some(Turn::Centre(node.id.clone()));
    }
    for (title, links) in graph.links(&node.id) {
        if links.is_empty() {
            continue;
        }
        ui.add_space(8.0);
        ui.strong(title);
        for link in links {
            ui.horizontal_wrapped(|ui| {
                if let Some(other) = link.other {
                    if look::link(ui.link(link.name())).clicked() {
                        turn = Some(Turn::Select(other.id.clone()));
                    }
                } else {
                    ui.label(link.name());
                }
                Tone::Weak.show(ui, &link.about);
            });
        }
    }
    turn
}

fn draw(
    ui: &mut Ui,
    graph: &GraphView,
    focus: Option<&Text>,
    selected: Option<&GraphNode>,
    fresh: &mut bool,
) -> Option<Turn> {
    let places = layout(graph, focus);
    let last = places.iter().fold((0, 0), |(right, bottom), (x, y)| {
        (right.max(*x), bottom.max(*y))
    });
    let step = NODE + GAP;
    let size = vec2((last.0 + 1) as f32 * step.x, (last.1 + 1) as f32 * step.y);
    let mut turn = None;
    ScrollArea::both()
        .id_salt("graph")
        .auto_shrink(false)
        .show(ui, |ui| {
            let (_, whole) = ui.allocate_space(size + Vec2::splat(2.0 * MARGIN));
            let start = whole.min + Vec2::splat(MARGIN);
            let rects: Vec<_> = places
                .iter()
                .map(|(x, y)| {
                    let corner = start + vec2(*x as f32 * step.x, *y as f32 * step.y);
                    Rect::from_min_size(corner, NODE)
                })
                .collect();
            let index: HashMap<&str, usize> = graph
                .nodes
                .iter()
                .enumerate()
                .map(|(at, node)| (node.id.raw(), at))
                .collect();
            for edge in &graph.edges {
                let ends = (index.get(edge.origin.raw()), index.get(edge.target.raw()));
                let (Some(from), Some(to)) = ends else {
                    continue;
                };
                let is_near =
                    selected.is_some_and(|node| node.id == edge.origin || node.id == edge.target);
                let colour = if is_near {
                    Tone::Busy.colour(ui)
                } else {
                    Tone::Weak.colour(ui).gamma_multiply(0.6)
                };
                arrow(ui, rects[*from], rects[*to], colour, is_near);
            }
            let mut focus = None;
            let chosen = selected.and_then(|node| index.get(node.id.raw())).copied();
            for (at, (node, rect)) in graph.nodes.iter().zip(rects).enumerate() {
                let id = ui.id().with(("node", node.id.raw()));
                if ui.memory(|memory| memory.has_focus(id))
                    && let Some(next) = neighbour(ui, &places, at)
                {
                    let next = &graph.nodes[next].id;
                    focus = Some(ui.id().with(("node", next.raw())));
                    turn = Some(Turn::Select(next.clone()));
                }
                let is_entry = at == chosen.unwrap_or(0);
                let shown = one_node(ui, id, node, rect, is_entry, chosen == Some(at));
                if is_entry {
                    look::first(fresh, &shown);
                }
                // A mouse selects first. The keyboard has selected already by moving here.
                if shown.clicked_by(PointerButton::Primary) && !shown.double_clicked() {
                    shown.request_focus();
                    turn = Some(Turn::Select(node.id.clone()));
                } else if shown.clicked() {
                    turn = Some(Turn::Centre(node.id.clone()));
                } else if shown.has_focus() && chosen.is_none() {
                    turn = Some(Turn::Select(node.id.clone()));
                }
            }
            // Not before every node is there: one that Tab does not reach drops the focus.
            if let Some(id) = focus {
                ui.memory_mut(|memory| memory.request_focus(id));
            }
        });
    turn
}

/// The node that an arrow key leads to.
fn neighbour(ui: &Ui, places: &[(usize, usize)], from: usize) -> Option<usize> {
    // Without this the arrow keys would also move the focus out of the graph.
    let arrows = EventFilter {
        horizontal_arrows: true,
        vertical_arrows: true,
        ..EventFilter::default()
    };
    let id = ui.memory(egui::Memory::focused)?;
    ui.memory_mut(|memory| memory.set_focus_lock_filter(id, arrows));
    let (column, row) = places[from];
    let others = places.iter().enumerate().filter(|(at, _)| *at != from);
    let nearest = |is_there: &dyn Fn(&(usize, usize)) -> bool| {
        others
            .clone()
            .filter(|(_, place)| is_there(place))
            .min_by_key(|(_, (x, y))| (x.abs_diff(column), y.abs_diff(row)))
            .map(|(at, _)| at)
    };
    if pressed(ui, Key::ArrowLeft) {
        nearest(&|(x, _)| *x < column)
    } else if pressed(ui, Key::ArrowRight) {
        nearest(&|(x, _)| *x > column)
    } else if pressed(ui, Key::ArrowUp) {
        nearest(&|(x, y)| *x == column && *y < row)
    } else if pressed(ui, Key::ArrowDown) {
        nearest(&|(x, y)| *x == column && *y > row)
    } else {
        None
    }
}

/// Only the selected node can be reached with Tab. A large graph would otherwise need
/// hundreds of steps.
fn one_node(
    ui: &Ui,
    id: Id,
    node: &GraphNode,
    rect: Rect,
    is_entry: bool,
    is_selected: bool,
) -> Response {
    let sense = if is_entry {
        Sense::click()
    } else {
        Sense::CLICK
    };
    let response = look::link(ui.interact(rect, id, sense));
    let name = node.name.line();
    response.widget_info(|| {
        let says = format!("{name}, {}, {}", node.about(), node.change);
        WidgetInfo::selected(WidgetType::Button, true, is_selected, says)
    });
    if ui.is_rect_visible(rect) {
        let tone = Tone::from(node.change).colour(ui);
        let look = ui.style().interact_selectable(&response, is_selected);
        let width = if is_selected { 2.5 } else { 1.0 };
        let fill = look.weak_bg_fill;
        let painter = ui.painter();
        painter.rect(rect, 5, fill, Stroke::new(width, tone), StrokeKind::Inside);
        let left = rect.left() + 8.0;
        let room = rect.width() - 16.0;
        let title = format!("{} {name}", node.sign());
        cut(
            ui,
            [left, rect.top() + 13.0],
            room,
            &title,
            look.text_color(),
        );
        let about = format!("{} in {}", node.kind.line(), node.source.line());
        let weak = if is_selected {
            look.text_color()
        } else {
            Tone::Weak.colour(ui)
        };
        cut(ui, [left, rect.top() + 29.0], room, &about, weak);
    }
    response
}

/// Draws an arrow from one box to another, around what is between them.
fn arrow(ui: &Ui, from: Rect, to: Rect, colour: Color32, is_near: bool) {
    let (start, end, away) = if from == to {
        return;
    } else if to.left() > from.right() {
        (from.right_center(), to.left_center(), [1.0, -1.0])
    } else if to.right() < from.left() {
        (from.left_center(), to.right_center(), [-1.0, 1.0])
    } else {
        (from.right_center(), to.right_center(), [1.0, 1.0])
    };
    let end = end + vec2(away[1] * 5.0, 0.0);
    let bend = ((end.x - start.x).abs() / 2.0).clamp(28.0, 120.0);
    let points = [
        start,
        pos2(start.x + away[0] * bend, start.y),
        pos2(end.x + away[1] * bend, end.y),
        end,
    ];
    let stroke = Stroke::new(if is_near { 2.0 } else { 1.0 }, colour);
    let line = CubicBezierShape::from_points_stroke(points, false, Color32::TRANSPARENT, stroke);
    ui.painter().add(line);
    let tip = |by: f32| pos2(end.x + away[1] * 6.0, end.y + by);
    let head: Vec<Pos2> = vec![pos2(end.x - away[1] * 4.0, end.y), tip(4.0), tip(-4.0)];
    ui.painter()
        .add(egui::Shape::convex_polygon(head, colour, Stroke::NONE));
}

/// Gives every node a column and a row. The changes, or the node in the centre, stand in
/// one column. What uses them is to the left and what they use is to the right.
fn layout(graph: &GraphView, focus: Option<&Text>) -> Vec<(usize, usize)> {
    let nodes = &graph.nodes;
    let index: HashMap<&str, usize> = nodes
        .iter()
        .enumerate()
        .map(|(at, node)| (node.id.raw(), at))
        .collect();
    let mut near = vec![Vec::new(); nodes.len()];
    for edge in &graph.edges {
        let ends = (index.get(edge.origin.raw()), index.get(edge.target.raw()));
        if let (Some(from), Some(to)) = ends
            && from != to
        {
            near[*from].push((*to, 1));
            near[*to].push((*from, -1));
        }
    }

    let is_start = |node: &GraphNode| match focus {
        Some(id) => node.id == *id,
        None => node.change != NodeChange::Unchanged,
    };
    let mut distance: Vec<Option<i32>> = vec![None; nodes.len()];
    let mut queue = VecDeque::new();
    for (at, node) in nodes.iter().enumerate() {
        if is_start(node) {
            distance[at] = Some(0);
            queue.push_back(at);
        }
    }
    while let Some(at) = queue.pop_front() {
        for (other, step) in &near[at] {
            if distance[*other].is_none() {
                distance[*other] = distance[at].map(|distance| distance + step);
                queue.push_back(*other);
            }
        }
    }

    let mut columns: BTreeMap<i32, Vec<usize>> = BTreeMap::new();
    for (at, distance) in distance.iter().enumerate() {
        columns.entry(distance.unwrap_or(0)).or_default().push(at);
    }
    let mut columns: Vec<_> = columns.into_values().collect();
    let mut rows = vec![0; nodes.len()];
    let settle = |column: &[usize], rows: &mut Vec<usize>| {
        for (row, at) in column.iter().enumerate() {
            rows[*at] = row;
        }
    };
    for column in &columns {
        settle(column, &mut rows);
    }
    // Neighbours come next to each other, so that fewer arrows cross.
    for _ in 0..4 {
        for column in &mut columns {
            let middle = |at: &usize| {
                let near = &near[*at];
                if near.is_empty() {
                    return rows[*at] * 1000;
                }
                near.iter()
                    .map(|(other, _)| rows[*other] * 1000)
                    .sum::<usize>()
                    / near.len()
            };
            column.sort_by_cached_key(middle);
            settle(column, &mut rows);
        }
    }
    let mut places = vec![(0, 0); nodes.len()];
    for (x, column) in columns.iter().enumerate() {
        for at in column {
            places[*at] = (x, rows[*at]);
        }
    }
    places
}

#[cfg(test)]
mod tests {
    use std::collections::HashSet;

    use serde_json::json;

    use super::*;

    fn graph(changed: &[&str], links: &[(&str, &str)]) -> GraphView {
        let mut names: Vec<&str> = Vec::new();
        for (from, to) in links {
            for name in [*from, *to] {
                if !names.contains(&name) {
                    names.push(name);
                }
            }
        }
        for name in changed {
            if !names.contains(name) {
                names.push(name);
            }
        }
        let nodes: Vec<_> = names
            .iter()
            .map(|name| {
                let change = if changed.contains(name) {
                    "changed"
                } else {
                    "unchanged"
                };
                json!({
                    "id": name, "source": "orders", "side": "head", "kind": "method",
                    "name": name, "language": "csharp", "path": "a.cs", "line": 1,
                    "change": change,
                })
            })
            .collect();
        let edges: Vec<_> = links
            .iter()
            .map(|(from, to)| {
                json!({
                    "origin": from, "target": to, "kind": "calls", "resolution": "exact",
                    "path": "a.cs", "line": 1,
                })
            })
            .collect();
        let graph = json!({
            "nodes": nodes, "edges": edges, "expires_at": "2030-01-01T00:00:00Z",
        });
        serde_json::from_value(graph).unwrap()
    }

    fn place(graph: &GraphView, focus: Option<&str>, name: &str) -> (usize, usize) {
        let at = graph
            .nodes
            .iter()
            .position(|node| node.id == *name)
            .unwrap();
        layout(graph, focus.map(Text::from).as_ref())[at]
    }

    #[test]
    fn users_are_left_of_the_change_and_what_it_uses_is_right() {
        let graph = graph(
            &["change"],
            &[("page", "user"), ("user", "change"), ("change", "store")],
        );
        let columns = ["page", "user", "change", "store"].map(|name| place(&graph, None, name).0);
        assert_eq!(columns, [0, 1, 2, 3]);
    }

    #[test]
    fn a_node_in_the_centre_takes_the_place_of_the_change() {
        let graph = graph(&["change"], &[("a", "change"), ("change", "b"), ("c", "b")]);
        assert_eq!(place(&graph, Some("b"), "b").0, 2);
        assert_eq!(place(&graph, Some("b"), "change").0, 1);
        assert_eq!(place(&graph, Some("b"), "c").0, 1);
        assert_eq!(place(&graph, Some("b"), "a").0, 0);
    }

    #[test]
    fn no_two_nodes_share_a_place() {
        let links = [
            ("a", "x"),
            ("b", "x"),
            ("x", "a"),
            ("x", "x"),
            ("x", "c"),
            ("c", "b"),
            ("missing", "d"),
        ];
        let mut graph = graph(&["x", "alone"], &links);
        graph.nodes.retain(|node| node.id != "missing");
        let places = layout(&graph, None);
        let different: HashSet<_> = places.iter().collect();
        assert_eq!(different.len(), graph.nodes.len());
        assert!(layout(&graph, Some(&Text::from("nowhere"))).len() == graph.nodes.len());
    }

    #[test]
    fn neighbours_stand_beside_each_other() {
        let graph = graph(
            &["x", "y"],
            &[("x", "p"), ("y", "q"), ("a", "y"), ("b", "x")],
        );
        for (one, other) in [("x", "p"), ("y", "q"), ("a", "y"), ("b", "x")] {
            assert_eq!(
                place(&graph, None, one).1,
                place(&graph, None, other).1,
                "{one}"
            );
        }
    }
}
