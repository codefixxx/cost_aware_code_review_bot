import pytest

from app.diff.parser import (
    DiffLimits,
    parse_unified_diff,
    prepare_diff_for_review,
)
from app.domain.models import FileChangeType

SAMPLE_UNIFIED_DIFF = """diff --git a/src/calc.py b/src/calc.py
index 1111111..2222222 100644
--- a/src/calc.py
+++ b/src/calc.py
@@ -10,4 +10,5 @@ def add(a, b):
     if a < 0:
         return 0
-    return a - b
+    # fixed addition
+    return a + b
diff --git a/src/new_helper.py b/src/new_helper.py
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/src/new_helper.py
@@ -0,0 +1,3 @@
+def greet(name: str) -> str:
+    return f"hello {name}"
+
"""


def test_parse_unified_diff_extracts_files_counts_and_changed_lines() -> None:
    pr_diff = parse_unified_diff(
        SAMPLE_UNIFIED_DIFF,
        repository="codefixxx/cost_aware_code_review_bot",
        pr_number=12,
        base_sha="base000",
        head_sha="head111",
    )
    assert pr_diff.repository == "codefixxx/cost_aware_code_review_bot"
    assert pr_diff.pr_number == 12
    assert pr_diff.files_changed == 2
    assert pr_diff.additions == 5
    assert pr_diff.deletions == 1

    calc = pr_diff.files[0]
    assert calc.path == "src/calc.py"
    assert calc.change_type == FileChangeType.MODIFIED
    assert calc.additions == 2
    assert calc.deletions == 1
    # Lines 10, 11 are context; line 12 was deleted; lines 12 and 13 are added in new file
    assert calc.changed_lines == {12, 13}
    assert calc.hunk_lines == {10, 11, 12, 13}
    assert calc.content_hash is not None and len(calc.content_hash) == 64

    helper = pr_diff.files[1]
    assert helper.path == "src/new_helper.py"
    assert helper.change_type == FileChangeType.ADDED
    assert helper.changed_lines == {1, 2, 3}


def test_parse_handles_deleted_renamed_and_binary_files() -> None:
    diff_text = """diff --git a/old_name.py b/new_name.py
similarity index 90%
rename from old_name.py
rename to new_name.py
index 1111111..2222222 100644
--- a/old_name.py
+++ b/new_name.py
@@ -1 +1 @@
-x = 1
+x = 2
diff --git a/obsolete.py b/obsolete.py
deleted file mode 100644
index 1111111..0000000
--- a/obsolete.py
+++ /dev/null
@@ -1,2 +0,0 @@
-def dead():
-    pass
diff --git a/assets/logo.png b/assets/logo.png
new file mode 100644
index 0000000..4444444
Binary files /dev/null and b/assets/logo.png differ
"""
    pr_diff = parse_unified_diff(diff_text, repository="org/repo")
    assert pr_diff.files_changed == 3

    renamed, deleted, binary = pr_diff.files
    assert renamed.change_type == FileChangeType.RENAMED
    assert renamed.previous_path == "old_name.py"
    assert renamed.path == "new_name.py"
    assert renamed.changed_lines == {1}

    assert deleted.change_type == FileChangeType.DELETED
    assert deleted.skip_reason == "deleted_file"
    assert deleted.changed_lines == set()
    assert deleted.hunk_lines == set()
    assert deleted.deleted_lines == {1, 2}

    assert binary.is_binary is True
    assert binary.skip_reason == "binary_file"


def test_filters_lockfiles_and_minified_files() -> None:
    diff_text = """diff --git a/package-lock.json b/package-lock.json
index 111..222 100644
--- a/package-lock.json
+++ b/package-lock.json
@@ -1 +1 @@
-"a": 1
+"a": 2
diff --git a/static/app.min.js b/static/app.min.js
index 111..222 100644
--- a/static/app.min.js
+++ b/static/app.min.js
@@ -1 +1 @@
-var a=1;
+var a=2;
diff --git a/app/main.py b/app/main.py
index 111..222 100644
--- a/app/main.py
+++ b/app/main.py
@@ -1 +1 @@
-x = 1
+x = 2
"""
    pr_diff = parse_unified_diff(diff_text, repository="org/repo")
    assert pr_diff.files[0].is_filtered is True
    assert pr_diff.files[0].skip_reason == "filtered_generated_or_lockfile"
    assert pr_diff.files[1].is_filtered is True
    assert pr_diff.files[1].skip_reason == "filtered_generated_or_lockfile"
    assert pr_diff.files[2].is_filtered is False
    assert pr_diff.files[2].skip_reason is None


def test_prepare_diff_marks_partial_on_oversized_pr_without_silent_truncation() -> None:
    diff_text = """diff --git a/a.py b/a.py
index 111..222 100644
--- a/a.py
+++ b/a.py
@@ -1,1 +1,3 @@
 x = 1
+y = 2
+z = 3
diff --git a/b.py b/b.py
index 111..222 100644
--- a/b.py
+++ b/b.py
@@ -1,1 +1,5 @@
 a = 1
+b = 2
+c = 3
+d = 4
+e = 5
"""
    pr_diff = parse_unified_diff(diff_text, repository="org/repo")
    prepared = prepare_diff_for_review(
        pr_diff,
        limits=DiffLimits(max_file_lines=100, max_pr_diff_lines=3, max_pr_files=10),
    )
    assert prepared.is_partial is True
    assert [f.path for f in prepared.included_files] == ["a.py"]
    assert prepared.skipped_files == {"b.py": "pr_diff_limit_exceeded"}


def test_prepare_diff_skips_oversized_single_file_explicitly() -> None:
    lines = "\n".join(f"+line_{i} = {i}" for i in range(10))
    diff_text = f"""diff --git a/huge.py b/huge.py
index 111..222 100644
--- a/huge.py
+++ b/huge.py
@@ -0,0 +1,10 @@
{lines}
diff --git a/small.py b/small.py
index 111..222 100644
--- a/small.py
+++ b/small.py
@@ -1 +1 @@
-x = 1
+x = 2
"""
    pr_diff = parse_unified_diff(diff_text, repository="org/repo")
    prepared = prepare_diff_for_review(
        pr_diff,
        limits=DiffLimits(max_file_lines=5, max_pr_diff_lines=100, max_pr_files=10),
    )
    assert prepared.is_partial is True
    assert [f.path for f in prepared.included_files] == ["small.py"]
    assert prepared.skipped_files == {"huge.py": "oversized_file"}


def test_content_hash_is_deterministic_and_sensitive_to_patch_changes() -> None:
    d1 = parse_unified_diff(SAMPLE_UNIFIED_DIFF, repository="org/repo")
    d2 = parse_unified_diff(SAMPLE_UNIFIED_DIFF, repository="org/repo")
    d3 = parse_unified_diff(
        SAMPLE_UNIFIED_DIFF.replace("return a + b", "return a + b + 1"),
        repository="org/repo",
    )
    assert d1.files[0].content_hash == d2.files[0].content_hash
    assert d1.files[0].content_hash != d3.files[0].content_hash


def test_empty_diff_raises_value_error() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_unified_diff("   \n  ", repository="org/repo")


def test_parse_multiple_hunks_and_deletion_only_hunk() -> None:
    diff_text = """diff --git a/src/service.py b/src/service.py
index 111..222 100644
--- a/src/service.py
+++ b/src/service.py
@@ -5,3 +5,4 @@ def first():
     a = 1
+    b = 2
     return a
@@ -20,3 +21,0 @@ def removed_guard():
-    if not user.is_admin:
-        raise PermissionError()
-    audit_log()
"""
    pr_diff = parse_unified_diff(diff_text, repository="org/repo")
    svc = pr_diff.files[0]
    assert svc.changed_lines == {6}
    assert svc.hunk_lines == {5, 6, 7}
    assert svc.deleted_lines == {20, 21, 22}
    assert svc.additions == 1
    assert svc.deletions == 3


def test_parse_typescript_and_go_diffs_accurately() -> None:
    diff_text = """diff --git a/src/service.ts b/src/service.ts
index 111..222 100644
--- a/src/service.ts
+++ b/src/service.ts
@@ -4,2 +4,3 @@ export function sum(a: number, b: number): number {
   const base = a;
+  const extra = b;
   return base + extra;
diff --git a/pkg/math.go b/pkg/math.go
index 111..222 100644
--- a/pkg/math.go
+++ b/pkg/math.go
@@ -1,2 +1,2 @@
-func oldAdd(a, b int) int { return a + b }
+func add(a, b int) int { return a + b }
 return
"""
    pr_diff = parse_unified_diff(diff_text, repository="org/multi")
    assert pr_diff.files_changed == 2
    ts_file, go_file = pr_diff.files
    assert ts_file.changed_lines == {5}
    assert ts_file.hunk_lines == {4, 5, 6}
    assert go_file.changed_lines == {1}
    assert go_file.deleted_lines == {1}
    assert go_file.hunk_lines == {1, 2}
