#![feature(register_tool)]
#![register_tool(servyi)]

// The dependson fixture: tags matched exactly, each with its comment.

// The code below checks the engine's tool surface as it is at this rev;
// an upgrade can move what the tools install (KetteVM#117), and this
// check must be revisited with it.
#[servyi::dependson(kettevm = "c856ff7")]
fn reads_the_engine() {}

// The number parser the names-above test builds on: its output for
// small numbers is asserted in the lints' own tests.
#[servyi::dependson(text2num = "2.8.0")]
fn parses_numbers() {}

fn main() {
    reads_the_engine();
    parses_numbers();
}
