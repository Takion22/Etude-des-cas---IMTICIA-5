#!/usr/bin/env python3
"""Boucle reproductible Generate -> Evaluate -> Refine pour une collection SVG."""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from evaluate_collection import evaluate  # noqa: E402


def load_requests(path: Path) -> list[dict[str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    requests = data.get("requests")
    if not isinstance(requests, list) or not requests:
        raise ValueError("le fichier de requêtes doit contenir une liste requests non vide")
    result = []
    for request in requests:
        if not isinstance(request, dict) or not isinstance(request.get("id"), str) or not isinstance(request.get("concept"), str):
            raise ValueError("chaque requête doit contenir id et concept")
        result.append(request)
    return result


def run_generator(command: str, request: dict, output: Path, feedback: Path | None) -> None:
    values = {
        "id": request["id"],
        "concept": request["concept"],
        "context": request.get("context", ""),
        "output": str(output),
        "feedback": str(feedback) if feedback else "",
    }
    try:
        argv = [part.format_map(values) for part in shlex.split(command)]
    except (KeyError, ValueError) as error:
        raise ValueError(f"commande generator invalide: {error}") from error
    completed = subprocess.run(argv, cwd=ROOT, check=False, text=True, capture_output=True)
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or "échec sans message"
        raise RuntimeError(f"génération échouée pour {request['id']}: {detail}")
    if not output.is_file():
        raise RuntimeError(f"le générateur n'a pas produit {output}")


def objective(result: dict) -> tuple[float, float, float]:
    scores = result["scores"]
    collection = result["collection"]
    return (
        float(collection["technical_rate"]),
        float(scores["collection_consistency"]),
        float(scores["readability"]),
    )


def write_feedback(path: Path, report: dict) -> None:
    path.write_text(json.dumps({
        "file": report["file"],
        "technical_errors": report["technical"]["errors"],
        "technical_warnings": report["technical"]["warnings"],
        "features": report["features"],
        "scores": report["scores"],
        "instruction": "Corriger les erreurs techniques et améliorer la lisibilité sans sortir de la spécification.",
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def refine(requests_path: Path, output: Path, generator: str, profile: Path | None, annotations: Path | None, attempts: int, xml_only: bool) -> dict:
    requests = load_requests(requests_path)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="iconforge-refine-") as temporary:
        work = Path(temporary) / "current"
        work.mkdir()
        feedback_dir = Path(temporary) / "feedback"
        feedback_dir.mkdir()

        for request in requests:
            run_generator(generator, request, work / f"{request['id']}.svg", None)

        current = evaluate(work, profile, annotations, xml_only)
        history = [{"iteration": 0, "objective": objective(current), "accepted": True}]

        for iteration in range(1, attempts + 1):
            candidate = Path(temporary) / f"candidate-{iteration}"
            candidate.mkdir()
            for request in requests:
                source = work / f"{request['id']}.svg"
                destination = candidate / source.name
                shutil.copy2(source, destination)
                report = next(item for item in current["files"] if item["file"] == str(source))
                feedback = feedback_dir / f"{request['id']}-{iteration}.json"
                write_feedback(feedback, report)
                run_generator(generator, request, destination, feedback)

            evaluated = evaluate(candidate, profile, annotations, xml_only)
            accepted = objective(evaluated) > objective(current)
            history.append({"iteration": iteration, "objective": objective(evaluated), "accepted": accepted})
            if not accepted:
                break
            work = candidate
            current = evaluated

        for path in work.glob("*.svg"):
            shutil.copy2(path, output / path.name)

    current["refinement"] = {
        "attempts_requested": attempts,
        "iterations": len(history) - 1,
        "history": history,
        "stopping_rule": "arrêt au premier candidat dont le tuple (taux technique, cohérence, lisibilité) n'est pas strictement meilleur",
    }
    return current


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="requêtes JSON")
    parser.add_argument("--output", required=True, type=Path, help="dossier de sortie")
    parser.add_argument("--generator", required=True, help="commande avec {id}, {concept}, {context}, {output}, {feedback}")
    parser.add_argument("--profile", type=Path, help="profil JSON ou specification.json")
    parser.add_argument("--annotations", type=Path, help="annotations sémantiques JSON")
    parser.add_argument("--attempts", type=int, default=2, help="nombre maximal de passes de raffinement")
    parser.add_argument("--xml-only", action="store_true", help="ignorer la mesure de zone utile")
    parser.add_argument("--json", action="store_true", help="sortie JSON détaillée")
    args = parser.parse_args()
    if args.attempts < 0:
        parser.error("--attempts doit être positif ou nul")
    try:
        result = refine(args.input, args.output, args.generator, args.profile, args.annotations, args.attempts, args.xml_only)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(f"Erreur de raffinement: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Itérations acceptées: {result['refinement']['iterations']}")
        print(f"Collection: {result['collection']['technically_valid']}/{result['collection']['files']} SVG valides")
        print(f"Cohérence: {result['scores']['collection_consistency'] * 100:.1f}/100")
        print(f"Lisibilité: {result['scores']['readability'] * 100:.1f}/100")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
