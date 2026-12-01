"""One-time safe mechanical conversion of operational model bases."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
APPS = (
    "academics", "students", "staff", "fees", "attendance", "exams",
    "expenses", "discipline", "homework", "hostel", "inventory", "library",
    "payroll", "timetable", "transport",
)

if __name__ == "__main__":
    for app in APPS:
        path = ROOT / app / "models.py"
        source = path.read_text(encoding="utf-8")
        updated = re.sub(r"(class\s+\w+)\(models\.Model\):", r"\1(SchoolScopedModel):", source)
        if updated != source:
            updated = "from schools.tenancy import SchoolScopedModel\n" + updated
            path.write_text(updated, encoding="utf-8")
            print(f"School-scoped: {app}")
