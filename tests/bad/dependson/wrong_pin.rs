#![feature(register_tool)]
#![register_tool(servyi)]

// The code below checks the engine's tool surface as it is at the pinned
// rev; the manifest holds a different one.
#[servyi::dependson(kettevm = "deadbee")]
fn main() {}
