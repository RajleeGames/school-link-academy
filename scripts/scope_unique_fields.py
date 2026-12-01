"""One-time conversion of legacy global unique codes to per-school constraints."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
APPS = (
    "academics", "students", "staff", "fees", "exams", "expenses",
    "discipline", "hostel", "inventory", "library", "timetable", "transport",
)

for app in APPS:
    path = ROOT / app / "models.py"
    source = path.read_text(encoding="utf-8")
    classes = list(re.finditer(r"^class (\w+)\(SchoolScopedModel\):", source, re.M))
    for i in range(len(classes) - 1, -1, -1):
        start = classes[i].start()
        end = classes[i + 1].start() if i + 1 < len(classes) else len(source)
        block = source[start:end]
        names = re.findall(r"^    (\w+) = models\.\w+Field\([^\n]*unique=True", block, re.M)
        if not names:
            continue
        block = block.replace("unique=True", "unique=False")
        name = classes[i].group(1)
        constraints = []
        for field in names:
            identifier = f"sl_uq_{app[:6]}_{name.lower()[:9]}_{field[:8]}"
            constraints.append(
                f"            models.UniqueConstraint(fields=['school', '{field}'], name='{identifier}'),"
            )
        prefix = "    class Meta:\n"
        assert prefix in block, (app, name)
        block = block.replace(prefix, prefix + "        constraints = [\n" + "\n".join(constraints) + "\n        ]\n", 1)
        source = source[:start] + block + source[end:]
        print(app, name, names)
    path.write_text(source, encoding="utf-8")
