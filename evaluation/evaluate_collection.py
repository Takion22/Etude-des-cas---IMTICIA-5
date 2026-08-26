#!/usr/bin/env python3
"""Évaluation reproductible de lisibilité et de cohérence d'une collection SVG."""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from validate_svg import load_profile, validate_file  # noqa: E402

GRAPHIC_TAGS = {"circle", "ellipse", "line", "path", "polygon", "polyline", "rect"}
FILLED_TAGS = {"circle", "ellipse", "path", "polygon", "polyline", "rect"}


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read_annotations(path: Path | None) -> dict[str, dict[str, float]]:
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("les annotations doivent être un objet JSON")
    result = {}
    for name, values in data.items():
        if not isinstance(values, dict):
            raise ValueError(f"annotations invalides pour {name}")
        result[name] = {
            key: max(0.0, min(1.0, float(value)))
            for key, value in values.items()
            if key in {"semantic_score", "readability_score"}
        }
    return result


def svg_features(path: Path, report: dict) -> dict[str, float | list[str]]:
    root = ET.fromstring(path.read_bytes())
    elements = list(root.iter())
    shapes = [element for element in elements if local_name(element.tag) in GRAPHIC_TAGS]
    filled = [element for element in shapes if local_name(element.tag) in FILLED_TAGS]
    colors = report["colors"]
    bounds = report.get("bounds")
    occupancy = 0.0
    if bounds:
        _, y_min, x_max, y_max = bounds
        viewbox = root.attrib.get("viewBox", "0 0 64 64").replace(",", " ").split()
        if len(viewbox) == 4:
            _, _, view_width, view_height = (float(value) for value in viewbox)
            occupancy = max(0.0, min(1.0, ((x_max - bounds[0]) * (y_max - y_min)) / (view_width * view_height)))
    return {
        "shape_count": float(len(shapes)),
        "filled_shape_count": float(len(filled)),
        "color_count": float(len(colors)),
        "occupancy": occupancy,
        "colors": colors,
    }


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def consistency(values: list[float], target: float | None = None) -> float:
    if not values:
        return 0.0
    average = mean(values)
    spread = mean([abs(value - average) for value in values])
    scale = max(abs(target) if target is not None else average, 1.0)
    return max(0.0, min(1.0, 1.0 - spread / scale))


def target_score(value: float, target: float, tolerance: float) -> float:
    return max(0.0, min(1.0, 1.0 - abs(value - target) / tolerance))


def jaccard(left: set[str], right: set[str]) -> float:
    union = left | right
    return 1.0 if not union else len(left & right) / len(union)


def evaluate(target: Path, profile_path: Path | None, annotations_path: Path | None, xml_only: bool) -> dict:
    profile = load_profile(profile_path)
    annotations = read_annotations(annotations_path)
    files = sorted(target.rglob("*.svg")) if target.is_dir() else [target]
    if not files:
        raise ValueError("aucun fichier SVG trouvé")

    reports = []
    for path in files:
        technical = validate_file(path, profile, xml_only=xml_only)
        features = svg_features(path, technical) if not technical["errors"] else {
            "shape_count": 0.0,
            "filled_shape_count": 0.0,
            "color_count": 0.0,
            "occupancy": 0.0,
            "colors": technical["colors"],
        }
        note = annotations.get(path.name, annotations.get(path.stem, {}))
        structure_score = mean([
            target_score(features["shape_count"], 8.0, 8.0),
            target_score(features["filled_shape_count"], 5.0, 5.0),
            target_score(features["occupancy"], 0.45, 0.45),
        ])
        readability_score = note.get("readability_score", structure_score)
        semantic_score = note.get("semantic_score")
        reports.append({
            "file": str(path),
            "technical": technical,
            "features": features,
            "scores": {
                "structure_proxy": round(structure_score, 4),
                "readability": round(readability_score, 4),
                "semantic": None if semantic_score is None else round(semantic_score, 4),
            },
        })

    valid_reports = [report for report in reports if report["technical"]["valid"]]
    feature_values = [report["features"] for report in valid_reports]
    palette_score = mean([
        jaccard(set(left["colors"]), set(right["colors"]))
        for index, left in enumerate(feature_values)
        for right in feature_values[index + 1 :]
    ]) if len(feature_values) > 1 else 1.0
    complexity_score = consistency([report["features"]["shape_count"] for report in valid_reports])
    density_score = consistency([report["features"]["filled_shape_count"] for report in valid_reports])
    geometry_score = consistency([report["features"]["occupancy"] for report in valid_reports])
    collection_score = 0.35 * palette_score + 0.25 * complexity_score + 0.2 * density_score + 0.2 * geometry_score
    semantic_values = [report["scores"]["semantic"] for report in reports if report["scores"]["semantic"] is not None]
    semantic_score = mean(semantic_values) if semantic_values else None
    readability_score = mean([report["scores"]["readability"] for report in reports])

    return {
        "profile": profile["name"],
        "collection": {
            "files": len(reports),
            "technically_valid": len(valid_reports),
            "technical_rate": round(len(valid_reports) / len(reports), 4),
        },
        "scores": {
            "collection_consistency": round(collection_score, 4),
            "readability": round(readability_score, 4),
            "semantic": None if semantic_score is None else round(semantic_score, 4),
        },
        "consistency_components": {
            "palette": round(palette_score, 4),
            "complexity": round(complexity_score, 4),
            "density": round(density_score, 4),
            "geometry": round(geometry_score, 4),
        },
        "files": reports,
        "semantic_evaluation": "annotations JSON" if semantic_values else "non mesuree: fournir --annotations pour le jugement conceptuel",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="fichier SVG ou dossier de collection")
    parser.add_argument("--profile", type=Path, help="profil JSON ou specification.json")
    parser.add_argument("--annotations", type=Path, help="JSON optionnel des scores semantic_score/readability_score")
    parser.add_argument("--xml-only", action="store_true", help="ignorer la mesure de zone utile")
    parser.add_argument("--json", action="store_true", help="sortie JSON détaillée")
    args = parser.parse_args()
    try:
        result = evaluate(args.target, args.profile, args.annotations, args.xml_only)
    except (OSError, ET.ParseError, json.JSONDecodeError, TypeError, ValueError, KeyError) as error:
        print(f"Erreur d'évaluation: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Collection: {result['collection']['technically_valid']}/{result['collection']['files']} SVG valides")
        print(f"Cohérence: {result['scores']['collection_consistency'] * 100:.1f}/100")
        print(f"Lisibilité: {result['scores']['readability'] * 100:.1f}/100")
        if result["scores"]["semantic"] is None:
            print("Sémantique: non mesurée (utiliser --annotations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
