#![feature(register_tool)]
#![register_tool(servyi)]

// A path dependency carries no pin for a tag to hold.
#[servyi::dependson(unpinned = "1.0")]
fn main() {}
