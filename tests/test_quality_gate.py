"""Regression checks for the gradual lint gate's debt accounting."""

from scripts.check_quality import compare_counts, fingerprint


def test_existing_violation_can_move_without_expanding_accepted_debt():
    before = fingerprint("app/example.py", "F811", "Redefinition from line 5", "  def example():")
    after = fingerprint("app/example.py", "F811", "Redefinition from line 25", "def example():")
    added, removed = compare_counts({after: 1}, {before: 1})
    assert not added
    assert not removed


def test_duplicate_existing_violation_is_new_debt():
    added, removed = compare_counts({"existing": 2}, {"existing": 1})
    assert added == {"existing": 1}
    assert not removed


def test_fixing_one_violation_cannot_hide_a_different_violation():
    before = fingerprint("app/example.py", "F821", "Undefined name `old`", "old()")
    after = fingerprint("app/example.py", "F821", "Undefined name `new`", "new()")
    added, removed = compare_counts({after: 1}, {before: 1})
    assert added == {after: 1}
    assert removed == {before: 1}


def test_same_line_in_another_file_is_not_grandfathered():
    before = fingerprint("app/first.py", "F821", "Undefined name `missing`", "missing()")
    after = fingerprint("app/second.py", "F821", "Undefined name `missing`", "missing()")
    added, removed = compare_counts({after: 1}, {before: 1})
    assert added == {after: 1}
    assert removed == {before: 1}
