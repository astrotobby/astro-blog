"""Optional CLIP-based semantic relevance QA for sampled scene frames."""
from __future__ import annotations
import argparse, json
from pathlib import Path
from typing import Any

def score_manifest(manifest_path: str | Path, model_name: str = "openai/clip-vit-base-patch32", threshold: float = 0.22) -> dict[str, Any]:
    try:
        import torch
        from PIL import Image
        from transformers import CLIPModel, CLIPProcessor
    except ImportError as exc:
        raise RuntimeError("Install requirements-visual-qa.txt to run semantic visual QA") from exc
    path = Path(manifest_path).resolve()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    scenes = manifest.get("scenes")
    if not isinstance(scenes, list) or not scenes: raise ValueError("Manifest must contain a non-empty scenes array")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = CLIPModel.from_pretrained(model_name).to(device).eval()
    processor = CLIPProcessor.from_pretrained(model_name)
    results = []
    for scene in scenes:
        narration, frame_names = str(scene.get("narration") or "").strip(), scene.get("frames") or []
        if not narration or not frame_names:
            results.append({"id": scene.get("id"), "status": "unscored", "reason": "missing narration or frames"}); continue
        scores = []
        for name in frame_names:
            frame_path = (path.parent / str(name)).resolve()
            if not frame_path.is_file(): continue
            image = Image.open(frame_path).convert("RGB")
            inputs = processor(text=[narration], images=[image], return_tensors="pt", padding=True).to(device)
            with torch.no_grad():
                output = model(**inputs)
                image_emb, text_emb = output.image_embeds, output.text_embeds
                image_emb = image_emb / image_emb.norm(dim=-1, keepdim=True)
                text_emb = text_emb / text_emb.norm(dim=-1, keepdim=True)
                scores.append(float((image_emb * text_emb).sum().item()))
        best = max(scores) if scores else None
        results.append({"id": scene.get("id"), "status": "pass" if best is not None and best >= threshold else "review",
                        "best_similarity": round(best, 4) if best is not None else None,
                        "frames_scored": len(scores), "threshold": threshold})
    scored = [r for r in results if r["best_similarity"] is not None]
    return {"schema_version": 1, "model": model_name, "device": device, "threshold": threshold,
            "scene_count": len(results), "scored_scene_count": len(scored),
            "pass_count": sum(r["status"] == "pass" for r in results),
            "review_count": sum(r["status"] != "pass" for r in results), "scenes": results,
            "note": "CLIP similarity is a triage signal, not proof of factual correctness. Human/source review remains required."}

def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", required=True); p.add_argument("--model", default="openai/clip-vit-base-patch32")
    p.add_argument("--threshold", type=float, default=0.22); p.add_argument("--output", required=True); p.add_argument("--strict", action="store_true")
    a = p.parse_args(); report = score_manifest(a.manifest, a.model, a.threshold)
    out = Path(a.output); out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Visual QA: {report['pass_count']}/{report['scene_count']} scenes passed")
    return 1 if a.strict and report["review_count"] else 0
if __name__ == "__main__": raise SystemExit(main())
