#![feature(register_tool)]
#![register_tool(servyi)]

// The comment sits above the struct, not above the tag: the gap and the
// code between them are what the lint must reject.
struct First;

#[servyi::dependson(kettevm = "c856ff7")]
fn main() {}
