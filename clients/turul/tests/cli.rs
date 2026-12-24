use std::process::{Command, Stdio};

#[test]
fn non_tty_defaults_to_help_and_no_tui_subcommand() {
    let mut cli = Command::new(env!("CARGO_BIN_EXE_turul"));
    let output = cli.stdin(Stdio::null()).output().unwrap();
    assert!(output.status.success());
    assert!(String::from_utf8(output.stdout).unwrap().contains("review"));
    assert!(!cli.arg("tui").output().unwrap().status.success());
}
