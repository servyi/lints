#![feature(register_tool)]
#![register_tool(servyi)]

// The pin must be a string.
#[servyi::dependson(kettevm = 42)]
fn main() {}
