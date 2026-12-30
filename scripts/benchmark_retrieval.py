"""Compare upstream and indexed search offline on identical synthetic data."""
import gc
import hashlib
import importlib.util
import random
import subprocess
import sys
import statistics
import tempfile
import timeit
import tracemalloc
from pathlib import Path
from types import ModuleType

# Run from the patched SkillBot checkout. No network or model is required.
ROOT = Path.cwd()
BASE_BLOB = "9a59dfb93b3829a67d66a83b05bc186ddc6d3639"  # upstream 21dc371, app/docs.py
DIGEST = "28af1b1b1932b75b623efc5170d7a50cdb949edd820ef776bde8614cf5648ece"


def load_module(name: str, path: Path) -> ModuleType:
    """Import the requested file without modifying the Git checkout."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def benchmark(root: Path) -> None:
    """Measure median search time, traced Python allocations and result equivalence."""
    if not (ROOT / "app/docs.py").is_file():
        raise SystemExit("Run from the SkillBot checkout on the patched main-based branch.")
    result = subprocess.run(["git", "cat-file", "blob", BASE_BLOB], capture_output=True)
    if result.returncode or hashlib.sha256(result.stdout).hexdigest() != DIGEST:
        raise SystemExit("Missing upstream 21dc371 docs.py. Fetch upstream main with history.")
    baseline_path = root / "baseline_docs.py"
    baseline_path.write_bytes(result.stdout)
    baseline_docs = load_module("baseline_docs", baseline_path)
    docs = load_module("indexed_docs", ROOT / "app/docs.py")
    if not hasattr(docs.Docs(root, "Org", []), "postings"):
        raise SystemExit("Apply the index patch before running this comparison.")
    rng = random.Random(24)
    repos = []
    vocab = [f"component{i}" for i in range(800)]
    for i in range(60):
        name = f"Project{i:03}"
        repos.append(dict(name=name, branch="main"))
        path = root / "Org" / name / "README.md"
        path.parent.mkdir(parents=True)
        data = []
        for j in range(100):
            terms = rng.choices(vocab, k=40)
            data.append(f"# Install module{i * 100 + j}\n" + " ".join(terms))
        path.write_text("\n".join(data), encoding="utf-8")
    queries = ["unknownword", "module425", "component12 component80",
               "Project012", "install", "install component3 module900"]
    models = []
    for cls in (baseline_docs.Docs, docs.Docs):
        build = timeit.repeat(lambda: cls(root, "Org", repos), number=1, repeat=3)
        gc.collect()
        tracemalloc.start()
        model = cls(root, "Org", repos)
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        models.append(model)
        print(cls.__module__, len(model.parts), "build ms", round(statistics.median(build)*1000, 1),
              "retained/peak MiB", round(current/2**20, 2), round(peak/2**20, 2))
    print("Median milliseconds per search [baseline, indexed]")
    for query in queries:
        values = []
        for model in models:
            runs = timeit.repeat(lambda: model.find(query), number=10, repeat=5)
            values.append(round(statistics.median(runs)*100, 3))
        print(query, values)
    mismatches = []
    for i in range(500):
        query = rng.choice(queries) if i < 50 else " ".join(rng.sample(vocab, rng.randint(1, 6)))
        if i % 3 == 0:
            query += f" Project{rng.randrange(60):03}"
        budget = rng.choice([0, 500, 1500, 3000, 7000])
        old, new = [[(p.repo,p.file,p.text,p.url) for p in m.find(query, budget)] for m in models]
        if old != new:
            mismatches.append((query,budget))
    print("Mismatches out of 500:", len(mismatches), mismatches[:2])
    if mismatches:
        raise SystemExit(1)

    print("Stress test: 1,000 passages with 40,000 distinct identifiers")
    for n, repo in enumerate(repos[:10]):
        path = root / "Org" / repo["name"] / "README.md"
        path.write_text("".join(
            "# Heading\n" + " ".join(f"id{n}x{i}y{j}" for j in range(40)) + "\n"
            for i in range(100)), encoding="utf-8")
    for cls in (baseline_docs.Docs, docs.Docs):
        gc.collect()
        tracemalloc.start()
        model = cls(root, "Org", repos[:10])
        current, _ = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        print(cls.__module__, "retained MiB", round(current / 2**20, 2))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        benchmark(Path(folder))
