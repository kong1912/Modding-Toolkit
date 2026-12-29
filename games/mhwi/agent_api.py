"""Headless-safe, JSON-serializable MHWI API for AI agents and scripted pipelines.

All functions keep upstream Modding Toolkit files untouched (aside from a minimal
telemetry hook in ``games/mhwi/batch_export.py``) and work cleanly under
``blender -b`` without popup dialogs or stdout scraping.
"""
import importlib
import json
import os
import sys

import bpy

from ...core import pre_export_check_ops as pec_ops
from . import batch_export


def _resolve_col(col_or_name):
    if col_or_name is None:
        return None
    if isinstance(col_or_name, str):
        col = bpy.data.collections.get(col_or_name)
        if col is None:
            raise ValueError(f"Collection not found: {col_or_name}")
        return col
    return col_or_name


def _resolve_obj(obj_or_name):
    if isinstance(obj_or_name, str):
        obj = bpy.data.objects.get(obj_or_name)
        if obj is None:
            raise ValueError(f"Object not found: {obj_or_name}")
        return obj
    return obj_or_name


def _to_jsonable(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_jsonable(v) for v in value]
    # NumPy / Blender scalar fallback
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    return str(value)


def _find_physics_preview():
    for name in ("mhw_physics_preview",):
        if name in sys.modules:
            mod = sys.modules[name]
        else:
            try:
                mod = importlib.import_module(name)
            except Exception:
                continue
        bake_mod = sys.modules.get(f"{name}.bake")
        if bake_mod is None:
            try:
                bake_mod = importlib.import_module(f"{name}.bake")
            except Exception:
                continue
        if hasattr(bake_mod, "verify_scene"):
            return bake_mod
    return None


def _count_report(categories):
    errors = 0
    infos = 0
    for cat in categories or []:
        for grp in cat.get("groups", []):
            for item in grp.get("items", []):
                sev = item.get("severity")
                if sev == "error":
                    errors += 1
                elif sev == "info":
                    infos += 1
    return errors, infos


def pre_export_check(pairs, natives_root: str = "", physics=None) -> dict:
    """Run Modding Toolkit's MHWI pre-export check headlessly and return JSON.

    Args:
        pairs: iterable of ``(part_label, mrl3_col_or_name_or_None, mod3_col_or_name_or_None)``.
        natives_root: optional path to the mod's ``nativePC`` root.
        physics: optional iterable of ``(part_label, ctc_col_or_name)``.
    """
    temp_cols = []
    try:
        resolved_pairs = []
        for part, mrl3_col, mod3_col in pairs:
            r_mrl3 = _resolve_col(mrl3_col)
            if r_mrl3 is None:
                r_mrl3 = bpy.data.collections.new(f"__tk_empty_mrl3_{part}__")
                temp_cols.append(r_mrl3)
            r_mod3 = _resolve_col(mod3_col)
            resolved_pairs.append((str(part), r_mrl3, r_mod3))
        resolved_physics = None
        if physics:
            resolved_physics = [
                (str(part), _resolve_col(ctc_col))
                for part, ctc_col in physics
            ]
        report, skipped, autofix_n = pec_ops.run_checks_multi(
            bpy.context,
            "MHWI",
            resolved_pairs,
            natives_root or "",
            physics=resolved_physics,
        )
    finally:
        for col in temp_cols:
            bpy.data.collections.remove(col)
    categories = _to_jsonable(report)
    error_count, info_count = _count_report(categories)
    return {
        "ok": error_count == 0,
        "error_count": int(error_count),
        "info_count": int(info_count),
        "autofix_count": int(autofix_n),
        "skipped": _to_jsonable(skipped),
        "categories": categories,
    }


def full_audit(
    pairs,
    natives_root: str = "",
    physics=None,
    shape_normal_mode: str = "AUTO",
) -> dict:
    """Run a unified pre-export audit across Modding Toolkit, MHW Model Editor, and Physics Preview."""
    tk_report = pre_export_check(pairs, natives_root=natives_root, physics=physics)

    editor_api = batch_export._find_mhw_editor_api()
    me_collections = {}
    me_ok = True
    seen_mod3 = []
    for _part, _mrl3_col, mod3_col in pairs:
        if mod3_col is None:
            continue
        col = _resolve_col(mod3_col)
        if col.name not in seen_mod3:
            seen_mod3.append(col.name)
            if editor_api is not None and hasattr(editor_api, "validate_collection"):
                rep = _to_jsonable(editor_api.validate_collection(col, shapeNormalMode=shape_normal_mode))
                me_collections[col.name] = rep
                if not rep.get("ok"):
                    me_ok = False
    model_editor = {
        "available": editor_api is not None and hasattr(editor_api, "validate_collection"),
        "ok": me_ok,
        "collections": me_collections,
    }

    pp_bake = _find_physics_preview()
    if pp_bake is not None:
        try:
            pp_raw = pp_bake.verify_scene(bpy.context.scene)
            pp_report = _to_jsonable(pp_raw)
            pp_ok = bool(pp_report.get("ok", True)) if isinstance(pp_report, dict) else True
            physics_preview = {"available": True, "ok": pp_ok, "report": pp_report}
        except Exception as err:
            physics_preview = {"available": True, "ok": False, "error": str(err)}
    else:
        physics_preview = {"available": False, "ok": True, "report": None}

    overall_ok = bool(tk_report["ok"] and model_editor["ok"] and physics_preview["ok"])
    return {
        "ok": overall_ok,
        "modding_toolkit": tk_report,
        "model_editor": model_editor,
        "physics_preview": physics_preview,
    }


def gen_mrl3(mod3_collection, preset: str | None = None) -> dict:
    """Generate an MRL3 collection from a MOD3 collection and return created names."""
    col = _resolve_col(mod3_collection)
    scene = bpy.context.scene
    settings = scene.mhwi_gen_settings
    settings.mesh_collection = col
    if preset is not None and hasattr(settings, "preset"):
        settings.preset = preset

    existing = {
        c.name for c in bpy.data.collections
        if c.get("~TYPE") == "MHW_MRL3_COLLECTION"
    }
    bpy.ops.mhwi.mrl3_gen_refresh()
    res = bpy.ops.mhwi.mrl3_gen_process()
    new_cols = [
        c.name for c in bpy.data.collections
        if c.name not in existing and c.get("~TYPE") == "MHW_MRL3_COLLECTION"
    ]
    mrl3_col = bpy.data.collections.get(new_cols[0]) if new_cols else None
    materials = []
    if mrl3_col is not None:
        materials = sorted(
            o.name for o in mrl3_col.all_objects
            if o.type == "EMPTY" and o.get("~TYPE") == "MHW_MRL3_MATERIAL"
        )
    return {
        "ok": res == {"FINISHED"} and mrl3_col is not None,
        "mod3_collection": col.name,
        "mrl3_collection": mrl3_col.name if mrl3_col is not None else None,
        "materials": materials,
    }


def export_piece(
    mod3_collection=None,
    mod3_path: str | None = None,
    mrl3_collection=None,
    mrl3_path: str | None = None,
    ctc_collection=None,
    ctc_path: str | None = None,
    export_ccl: bool = True,
    shape_normal_mode: str = "AUTO",
    invisible_mantles_mod_fix: bool = True,
) -> dict:
    """Export any subset of MOD3/MRL3/CTC/CCL for a single armor piece and return JSON."""
    editor_api = batch_export._find_mhw_editor_api()
    outputs = []
    ok_all = True

    if mod3_collection is not None and mod3_path:
        col = _resolve_col(mod3_collection)
        if editor_api is not None:
            rep = _to_jsonable(editor_api.export_mod3(
                mod3_path,
                col,
                shapeNormalMode=shape_normal_mode,
                invisibleMantlesModFix=bool(invisible_mantles_mod_fix),
            ))
            ok = bool(rep.get("ok"))
            outputs.append({"type": "MOD3", "collection": col.name, "filepath": mod3_path, "ok": ok, "report": rep})
        else:
            try:
                batch_export._do_export_mod3(mod3_path, col.name)
                ok = True
                outputs.append({"type": "MOD3", "collection": col.name, "filepath": mod3_path, "ok": True})
            except Exception as err:
                ok = False
                outputs.append({"type": "MOD3", "collection": col.name, "filepath": mod3_path, "ok": False, "error": str(err)})
        ok_all = ok_all and ok

    if mrl3_collection is not None and mrl3_path:
        col = _resolve_col(mrl3_collection)
        try:
            batch_export._do_export_mrl3(mrl3_path, col.name)
            outputs.append({"type": "MRL3", "collection": col.name, "filepath": mrl3_path, "ok": True})
        except Exception as err:
            ok_all = False
            outputs.append({"type": "MRL3", "collection": col.name, "filepath": mrl3_path, "ok": False, "error": str(err)})

    if ctc_collection is not None and ctc_path:
        col = _resolve_col(ctc_collection)
        try:
            batch_export._do_export_ctc(ctc_path, col.name, bool(export_ccl))
            outputs.append({"type": "CTC", "collection": col.name, "filepath": ctc_path, "ok": True, "export_ccl": bool(export_ccl)})
        except Exception as err:
            ok_all = False
            outputs.append({"type": "CTC", "collection": col.name, "filepath": ctc_path, "ok": False, "error": str(err)})

    return {"ok": ok_all, "outputs": outputs}


def export_manifest(items) -> dict:
    """Export multiple pieces from a list of dicts or a JSON manifest file path."""
    if isinstance(items, str):
        with open(items, "r", encoding="utf-8") as f:
            raw = json.load(f)
        entries = raw["items"] if isinstance(raw, dict) else raw
    else:
        entries = list(items)

    results = []
    succeeded = 0
    failed = 0
    for entry in entries:
        try:
            res = export_piece(
                mod3_collection=entry.get("mod3_collection"),
                mod3_path=entry.get("mod3_path"),
                mrl3_collection=entry.get("mrl3_collection"),
                mrl3_path=entry.get("mrl3_path"),
                ctc_collection=entry.get("ctc_collection"),
                ctc_path=entry.get("ctc_path"),
                export_ccl=entry.get("export_ccl", True),
                shape_normal_mode=entry.get("shape_normal_mode", "AUTO"),
                invisible_mantles_mod_fix=entry.get("invisible_mantles_mod_fix", True),
            )
            ok = bool(res.get("ok"))
        except Exception as err:
            res = {"ok": False, "error": str(err), "outputs": []}
            ok = False
        results.append(res)
        if ok:
            succeeded += 1
        else:
            failed += 1

    return {
        "ok": failed == 0,
        "total": len(entries),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
    }


def get_last_batch_report() -> list[dict]:
    """Return structured reports collected during the latest batch_export run."""
    return _to_jsonable(batch_export.get_last_export_reports())
