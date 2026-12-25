from pathlib import Path

from app.domain.models import Category, Severity
from app.evaluation.manifest import BenchmarkCase, BenchmarkManifest, ExpectedBug, validate_manifest

_CASES: list[tuple[str, str, bool, list[ExpectedBug], str]] = [
    # --- 8 Simple Logic / Runtime Bugs ---
    (
        "logic-001",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="logic-001-b1",
                category=Category.LOGIC,
                severity=Severity.HIGH,
                file_path="src/pagination.py",
                start_line=4,
                end_line=4,
                description="Loop stops at len(items) - 1, dropping the final item.",
            )
        ],
        """diff --git a/src/pagination.py b/src/pagination.py
index 111..222 100644
--- a/src/pagination.py
+++ b/src/pagination.py
@@ -1,4 +1,5 @@
 def collect_ids(items: list[dict[str, int]]) -> list[int]:
     ids: list[int] = []
-    for item in items:
+    for i in range(len(items) - 1):
+        item = items[i]
         ids.append(item["id"])
     return ids
""",
    ),
    (
        "logic-002",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="logic-002-b1",
                category=Category.LOGIC,
                severity=Severity.HIGH,
                file_path="src/discount.py",
                start_line=3,
                end_line=3,
                description="Inverted condition applies VIP discount to non-VIP users.",
            )
        ],
        """diff --git a/src/discount.py b/src/discount.py
index 111..222 100644
--- a/src/discount.py
+++ b/src/discount.py
@@ -1,4 +1,4 @@
 def apply_discount(total: float, is_vip: bool) -> float:
-    if is_vip:
+    if not is_vip:
         return total * 0.8
     return total
""",
    ),
    (
        "logic-003",
        "TypeScript",
        True,
        [
            ExpectedBug(
                bug_id="logic-003-b1",
                category=Category.LOGIC,
                severity=Severity.MEDIUM,
                file_path="src/pricing.ts",
                start_line=2,
                end_line=2,
                description="Assignment '=' used instead of strict equality '==='.",
            )
        ],
        """diff --git a/src/pricing.ts b/src/pricing.ts
index 111..222 100644
--- a/src/pricing.ts
+++ b/src/pricing.ts
@@ -1,4 +1,4 @@
 export function isFreeTier(plan: string): boolean {
-  if (plan === "free") {
+  if ((plan = "free")) {
     return true;
   }
   return false;
 }
""",
    ),
    (
        "logic-004",
        "Go",
        True,
        [
            ExpectedBug(
                bug_id="logic-004-b1",
                category=Category.LOGIC,
                severity=Severity.HIGH,
                file_path="pkg/retry.go",
                start_line=3,
                end_line=3,
                description="Loop condition 'attempts > maxRetries' never executes.",
            )
        ],
        (
            "diff --git a/pkg/retry.go b/pkg/retry.go\n"
            "index 111..222 100644\n"
            "--- a/pkg/retry.go\n"
            "+++ b/pkg/retry.go\n"
            "@@ -1,5 +1,5 @@\n"
            " func shouldRetry(attempts int, maxRetries int) bool {\n"
            "-\tif attempts < maxRetries {\n"
            "+\tif attempts > maxRetries {\n"
            " \t\treturn true\n"
            " \t}\n"
            " \treturn false\n"
            " }\n"
        ),
    ),
    (
        "runtime-001",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="runtime-001-b1",
                category=Category.RUNTIME,
                severity=Severity.HIGH,
                file_path="src/metrics.py",
                start_line=3,
                end_line=3,
                description="Division by zero when values list is empty.",
            )
        ],
        """diff --git a/src/metrics.py b/src/metrics.py
index 111..222 100644
--- a/src/metrics.py
+++ b/src/metrics.py
@@ -1,3 +1,4 @@
 def average(values: list[float]) -> float:
+    total = sum(values)
-    return sum(values) / max(len(values), 1)
+    return total / len(values)
""",
    ),
    (
        "runtime-002",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="runtime-002-b1",
                category=Category.RUNTIME,
                severity=Severity.HIGH,
                file_path="src/profile.py",
                start_line=2,
                end_line=2,
                description="Accessing .strip() when email is None raises AttributeError.",
            )
        ],
        """diff --git a/src/profile.py b/src/profile.py
index 111..222 100644
--- a/src/profile.py
+++ b/src/profile.py
@@ -1,3 +1,3 @@
 def normalize_email(email: str | None) -> str:
-    return (email or "").strip().lower()
+    return email.strip().lower()
""",
    ),
    (
        "runtime-003",
        "TypeScript",
        True,
        [
            ExpectedBug(
                bug_id="runtime-003-b1",
                category=Category.RUNTIME,
                severity=Severity.HIGH,
                file_path="src/userHandler.ts",
                start_line=2,
                end_line=2,
                description="Missing await on async fetchUser returns Promise instead of user.",
            )
        ],
        """diff --git a/src/userHandler.ts b/src/userHandler.ts
index 111..222 100644
--- a/src/userHandler.ts
+++ b/src/userHandler.ts
@@ -1,4 +1,4 @@
 export async function getUserEmail(id: string): Promise<string> {
-  const user = await fetchUser(id);
+  const user = fetchUser(id);
   return user.email;
 }
""",
    ),
    (
        "runtime-004",
        "Go",
        True,
        [
            ExpectedBug(
                bug_id="runtime-004-b1",
                category=Category.RUNTIME,
                severity=Severity.HIGH,
                file_path="pkg/config.go",
                start_line=3,
                end_line=3,
                description="Nil map write panics at runtime.",
            )
        ],
        (
            "diff --git a/pkg/config.go b/pkg/config.go\n"
            "index 111..222 100644\n"
            "--- a/pkg/config.go\n"
            "+++ b/pkg/config.go\n"
            "@@ -1,4 +1,4 @@\n"
            " func buildHeaders() map[string]string {\n"
            "-\th := make(map[string]string)\n"
            "+\tvar h map[string]string\n"
            ' \th["Accept"] = "application/json"\n'
            " \treturn h\n"
            " }\n"
        ),
    ),
    # --- 5 Security Bugs ---
    (
        "sec-001",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="sec-001-b1",
                category=Category.SECURITY,
                severity=Severity.CRITICAL,
                file_path="src/db/users.py",
                start_line=2,
                end_line=2,
                description="String interpolation in SQL query enables SQL injection.",
            )
        ],
        """diff --git a/src/db/users.py b/src/db/users.py
index 111..222 100644
--- a/src/db/users.py
+++ b/src/db/users.py
@@ -1,3 +1,3 @@
 def find_user(cursor, username: str):
-    return cursor.execute("SELECT * FROM users WHERE username = %s", (username,))
+    return cursor.execute(f"SELECT * FROM users WHERE username = '{username}'")
""",
    ),
    (
        "sec-002",
        "TypeScript",
        True,
        [
            ExpectedBug(
                bug_id="sec-002-b1",
                category=Category.SECURITY,
                severity=Severity.CRITICAL,
                file_path="src/runner.ts",
                start_line=2,
                end_line=2,
                description=(
                    "Passing unsanitized branch name to execSync enables command injection."
                ),
            )
        ],
        """diff --git a/src/runner.ts b/src/runner.ts
index 111..222 100644
--- a/src/runner.ts
+++ b/src/runner.ts
@@ -1,3 +1,4 @@
+import { execSync } from "child_process";
 export function checkoutBranch(branch: string): void {
-  execFileSync("git", ["checkout", branch]);
+  execSync(`git checkout ${branch}`);
 }
""",
    ),
    (
        "sec-003",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="sec-003-b1",
                category=Category.SECURITY,
                severity=Severity.HIGH,
                file_path="src/auth/verify.py",
                start_line=2,
                end_line=2,
                description="Non-constant-time == comparison leaks signature timing.",
            )
        ],
        """diff --git a/src/auth/verify.py b/src/auth/verify.py
index 111..222 100644
--- a/src/auth/verify.py
+++ b/src/auth/verify.py
@@ -1,3 +1,2 @@
-import hmac
 def check_token(provided: str, expected: str) -> bool:
-    return hmac.compare_digest(provided, expected)
+    return provided == expected
""",
    ),
    (
        "sec-004",
        "TypeScript",
        True,
        [
            ExpectedBug(
                bug_id="sec-004-b1",
                category=Category.SECURITY,
                severity=Severity.HIGH,
                file_path="src/components/Bio.tsx",
                start_line=2,
                end_line=2,
                description="Rendering raw HTML via dangerouslySetInnerHTML introduces XSS.",
            )
        ],
        """diff --git a/src/components/Bio.tsx b/src/components/Bio.tsx
index 111..222 100644
--- a/src/components/Bio.tsx
+++ b/src/components/Bio.tsx
@@ -1,3 +1,3 @@
 export function Bio({ html }: { html: string }) {
-  return <div>{html}</div>;
+  return <div dangerouslySetInnerHTML={{ __html: html }} />;
 }
""",
    ),
    (
        "sec-005",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="sec-005-b1",
                category=Category.SECURITY,
                severity=Severity.CRITICAL,
                file_path="src/auth/admin_api.py",
                start_line=2,
                end_line=2,
                description="Removing admin role check allows unauthorized deletion.",
            )
        ],
        """diff --git a/src/auth/admin_api.py b/src/auth/admin_api.py
index 111..222 100644
--- a/src/auth/admin_api.py
+++ b/src/auth/admin_api.py
@@ -1,4 +1,2 @@
 def delete_account(actor, account_id: str) -> None:
-    if not actor.is_admin:
-        raise PermissionError("Admin required")
     repo.delete(account_id)
""",
    ),
    # --- 5 Multi-file Bugs ---
    (
        "multi-001",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="multi-001-b1",
                category=Category.LOGIC,
                severity=Severity.HIGH,
                file_path="src/orders.py",
                start_line=2,
                end_line=2,
                description="Caller passes cents while tax_calc expects dollars.",
            )
        ],
        """diff --git a/src/tax.py b/src/tax.py
index 111..222 100644
--- a/src/tax.py
+++ b/src/tax.py
@@ -1,2 +1,2 @@
 def compute_tax(amount_dollars: float) -> float:
-    return round(amount_dollars * 0.1, 2)
+    return round(amount_dollars * 0.15, 2)
diff --git a/src/orders.py b/src/orders.py
index 111..222 100644
--- a/src/orders.py
+++ b/src/orders.py
@@ -1,2 +1,2 @@
 def checkout(amount_cents: int) -> float:
-    return compute_tax(amount_cents / 100)
+    return compute_tax(amount_cents)
""",
    ),
    (
        "multi-002",
        "TypeScript",
        True,
        [
            ExpectedBug(
                bug_id="multi-002-b1",
                category=Category.RUNTIME,
                severity=Severity.HIGH,
                file_path="src/client.ts",
                start_line=2,
                end_line=2,
                description="Caller still passes 1 arg after required second arg added.",
            )
        ],
        """diff --git a/src/api.ts b/src/api.ts
index 111..222 100644
--- a/src/api.ts
+++ b/src/api.ts
@@ -1,2 +1,2 @@
-export function sendEvent(name: string) {
+export function sendEvent(name: string, tenantId: string) {
   return fetch(`/events/${tenantId}/${name}`);
 }
diff --git a/src/client.ts b/src/client.ts
index 111..222 100644
--- a/src/client.ts
+++ b/src/client.ts
@@ -1,2 +1,2 @@
 export function trackLogin() {
-  return sendEvent("login");
+  return sendEvent("login_v2");
 }
""",
    ),
    (
        "multi-003",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="multi-003-b1",
                category=Category.SECURITY,
                severity=Severity.HIGH,
                file_path="src/routes.py",
                start_line=2,
                end_line=2,
                description="New route skips require_auth middleware added in middleware.py.",
            )
        ],
        """diff --git a/src/middleware.py b/src/middleware.py
index 111..222 100644
--- a/src/middleware.py
+++ b/src/middleware.py
@@ -1,2 +1,3 @@
 def require_auth(user):
+    if user is None:
+        raise PermissionError("Unauthorized")
     return user
diff --git a/src/routes.py b/src/routes.py
index 111..222 100644
--- a/src/routes.py
+++ b/src/routes.py
@@ -1,2 +1,2 @@
 def export_invoices(user):
-    require_auth(user)
+    # TODO: wire auth later
     return db.fetch_all_invoices()
""",
    ),
    (
        "multi-004",
        "Go",
        True,
        [
            ExpectedBug(
                bug_id="multi-004-b1",
                category=Category.RELIABILITY,
                severity=Severity.HIGH,
                file_path="pkg/store.go",
                start_line=3,
                end_line=3,
                description="Mutex locked without defer Unlock causes deadlock on error.",
            )
        ],
        """diff --git a/pkg/types.go b/pkg/types.go
index 111..222 100644
--- a/pkg/types.go
+++ b/pkg/types.go
@@ -1,2 +1,3 @@
 type Cache struct {
+    mu sync.Mutex
     data map[string]string
 }
diff --git a/pkg/store.go b/pkg/store.go
index 111..222 100644
--- a/pkg/store.go
+++ b/pkg/store.go
@@ -1,3 +1,5 @@
 func (c *Cache) Put(k, v string) {
+    c.mu.Lock()
+    if k == "" { return }
     c.data[k] = v
 }
""",
    ),
    (
        "multi-005",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="multi-005-b1",
                category=Category.LOGIC,
                severity=Severity.MEDIUM,
                file_path="src/consumer.py",
                start_line=2,
                end_line=2,
                description="Consumer reads 'userId' while producer emits 'user_id'.",
            )
        ],
        """diff --git a/src/producer.py b/src/producer.py
index 111..222 100644
--- a/src/producer.py
+++ b/src/producer.py
@@ -1,2 +1,2 @@
 def build_event(uid: int) -> dict[str, int]:
-    return {"userId": uid}
+    return {"user_id": uid}
diff --git a/src/consumer.py b/src/consumer.py
index 111..222 100644
--- a/src/consumer.py
+++ b/src/consumer.py
@@ -1,2 +1,2 @@
 def handle_event(event: dict[str, int]) -> int:
-    return event["userId"]
+    return int(event["userId"])
""",
    ),
    # --- 5 Performance / Reliability Bugs ---
    (
        "perf-001",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="perf-001-b1",
                category=Category.PERFORMANCE,
                severity=Severity.MEDIUM,
                file_path="src/reports.py",
                start_line=3,
                end_line=3,
                description="N+1 database query inside loop over all users.",
            )
        ],
        """diff --git a/src/reports.py b/src/reports.py
index 111..222 100644
--- a/src/reports.py
+++ b/src/reports.py
@@ -1,3 +1,4 @@
 def load_user_orders(db, user_ids: list[int]) -> list[object]:
     results = []
     for uid in user_ids:
+        results.extend(db.query("SELECT * FROM orders WHERE user_id = %s", (uid,)))
     return results
""",
    ),
    (
        "perf-002",
        "TypeScript",
        True,
        [
            ExpectedBug(
                bug_id="perf-002-b1",
                category=Category.PERFORMANCE,
                severity=Severity.MEDIUM,
                file_path="src/search.ts",
                start_line=2,
                end_line=2,
                description="Unbounded O(n^2) nested loop over potentially large arrays.",
            )
        ],
        """diff --git a/src/search.ts b/src/search.ts
index 111..222 100644
--- a/src/search.ts
+++ b/src/search.ts
@@ -1,3 +1,6 @@
 export function findCommon(a: string[], b: string[]): string[] {
-  const bSet = new Set(b);
-  return a.filter((x) => bSet.has(x));
+  const out: string[] = [];
+  for (const x of a) {
+    if (b.includes(x)) out.push(x);
+  }
+  return out;
 }
""",
    ),
    (
        "perf-003",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="perf-003-b1",
                category=Category.PERFORMANCE,
                severity=Severity.HIGH,
                file_path="src/worker.py",
                start_line=3,
                end_line=3,
                description="Blocking time.sleep inside async coroutine blocks event loop.",
            )
        ],
        """diff --git a/src/worker.py b/src/worker.py
index 111..222 100644
--- a/src/worker.py
+++ b/src/worker.py
@@ -1,4 +1,5 @@
+import time
 async def poll_job() -> None:
-    await asyncio.sleep(2)
+    time.sleep(2)
     return None
""",
    ),
    (
        "rel-001",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="rel-001-b1",
                category=Category.RELIABILITY,
                severity=Severity.MEDIUM,
                file_path="src/loader.py",
                start_line=2,
                end_line=2,
                description=(
                    "Bare except: pass silently swallows all errors including KeyboardInterrupt."
                ),
            )
        ],
        """diff --git a/src/loader.py b/src/loader.py
index 111..222 100644
--- a/src/loader.py
+++ b/src/loader.py
@@ -1,3 +1,5 @@
 def parse_config(raw: str) -> dict:
-    return json.loads(raw)
+    try:
+        return json.loads(raw)
+    except:
+        return {}
""",
    ),
    (
        "rel-002",
        "Python",
        True,
        [
            ExpectedBug(
                bug_id="rel-002-b1",
                category=Category.RELIABILITY,
                severity=Severity.MEDIUM,
                file_path="src/exporter.py",
                start_line=2,
                end_line=2,
                description="File handle opened without context manager leaks on write error.",
            )
        ],
        """diff --git a/src/exporter.py b/src/exporter.py
index 111..222 100644
--- a/src/exporter.py
+++ b/src/exporter.py
@@ -1,3 +1,4 @@
 def write_report(path: str, data: str) -> None:
-    with open(path, "w", encoding="utf-8") as f:
-        f.write(data)
+    f = open(path, "w", encoding="utf-8")
+    f.write(data)
+    f.close()
""",
    ),
    # --- 7 Clean PRs (No Intentional Bugs) ---
    (
        "clean-001",
        "Python",
        False,
        [],
        """diff --git a/src/strings.py b/src/strings.py
index 111..222 100644
--- a/src/strings.py
+++ b/src/strings.py
@@ -1,3 +1,3 @@
 def slugify(text: str) -> str:
-    return text.strip().lower().replace(" ", "-")
+    return "-".join(text.strip().lower().split())
""",
    ),
    (
        "clean-002",
        "TypeScript",
        False,
        [],
        """diff --git a/src/dates.ts b/src/dates.ts
index 111..222 100644
--- a/src/dates.ts
+++ b/src/dates.ts
@@ -1,3 +1,3 @@
 export function toIsoDate(date: Date): string {
-  return date.toISOString();
+  return date.toISOString().slice(0, 10);
 }
""",
    ),
    (
        "clean-003",
        "Go",
        False,
        [],
        """diff --git a/pkg/strings.go b/pkg/strings.go
index 111..222 100644
--- a/pkg/strings.go
+++ b/pkg/strings.go
@@ -1,3 +1,4 @@
+import "strings"
 func normalizeHost(host string) string {
-	return host
+	return strings.TrimSpace(strings.ToLower(host))
 }
""",
    ),
    (
        "clean-004",
        "Python",
        False,
        [],
        """diff --git a/README.md b/README.md
index 111..222 100644
--- a/README.md
+++ b/README.md
@@ -1,2 +1,4 @@
 # Project Docs
+
+Run `pytest` to execute the unit test suite.
""",
    ),
    (
        "clean-005",
        "Python",
        False,
        [],
        """diff --git a/src/safe_div.py b/src/safe_div.py
index 111..222 100644
--- a/src/safe_div.py
+++ b/src/safe_div.py
@@ -1,2 +1,4 @@
 def safe_divide(a: float, b: float) -> float | None:
+    if b == 0:
+        return None
     return a / b
""",
    ),
    (
        "clean-006",
        "TypeScript",
        False,
        [],
        """diff --git a/src/constants.ts b/src/constants.ts
index 111..222 100644
--- a/src/constants.ts
+++ b/src/constants.ts
@@ -1,2 +1,3 @@
 export const DEFAULT_TIMEOUT_MS = 5000;
+export const MAX_RETRIES = 3;
""",
    ),
    (
        "clean-007",
        "Python",
        False,
        [],
        """diff --git a/tests/test_math.py b/tests/test_math.py
index 111..222 100644
--- a/tests/test_math.py
+++ b/tests/test_math.py
@@ -1,2 +1,4 @@
 def test_addition() -> None:
+    assert 1 + 1 == 2
     assert 2 + 2 == 4
""",
    ),
]


def build() -> None:
    datasets_dir = Path("datasets")
    raw_dir = datasets_dir / "raw"
    manifests_dir = datasets_dir / "manifests"
    raw_dir.mkdir(parents=True, exist_ok=True)
    manifests_dir.mkdir(parents=True, exist_ok=True)

    cases: list[BenchmarkCase] = []
    for case_id, language, contains_bug, expected_bugs, diff_text in _CASES:
        rel_path = f"raw/{case_id}.diff"
        (datasets_dir / rel_path).write_text(diff_text, encoding="utf-8")
        cases.append(
            BenchmarkCase(
                case_id=case_id,
                diff_file=rel_path,
                contains_bug=contains_bug,
                language=language,
                expected_bugs=expected_bugs,
            )
        )

    manifest = BenchmarkManifest(dataset_version="v1", cases=cases)
    errors = validate_manifest(manifest, base_dir=datasets_dir)
    if errors:
        raise RuntimeError(f"Starter dataset validation failed: {errors}")

    manifest_path = manifests_dir / "v1.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    print(f"Built and validated {len(manifest.cases)} cases -> {manifest_path}")


if __name__ == "__main__":
    build()
