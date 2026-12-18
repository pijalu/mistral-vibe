//! Fuzzy scoring: `:` is a word boundary for directory, model and config completion.

use vibe_rs::utils::fuzzy::score;

#[test]
fn a_colon_is_a_word_boundary() {
    // `/goal:list` matches "gl" at the `:` boundary, like `/` and `-` do.
    let colon = score("gl", "goal:list");
    let slash = score("gl", "goal/list");
    assert!(colon.is_some(), "':' boundary matches: {colon:?}");
    assert_eq!(colon, slash, "':' scores like '/': {colon:?} vs {slash:?}");
}

#[test]
fn a_colon_boundary_scores_above_a_plain_subsequence() {
    // Matching at the `:` boundary beats scattering the same letters.
    let boundary = score("gl", "goal:list").unwrap();
    let scattered = score("gl", "g o a l l i s t").unwrap();
    assert!(
        boundary > scattered,
        "boundary {boundary} beats scattered {scattered}"
    );
}

#[test]
fn colon_boundaries_work_for_model_and_config_names() {
    // The same `:` rule applies to `provider:model` and `section:key` completion.
    assert!(score("pm", "provider:model").is_some());
    assert!(score("sk", "section:key").is_some());
    // A colon in the pattern still matches a colon in the text.
    assert!(score("g:l", "goal:list").is_some());
}
