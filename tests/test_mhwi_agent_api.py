"""Headless Blender verification for games/mhwi/agent_api.py and batch_export integration."""
import argparse
import importlib
import json
import os
import sys
import tempfile


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else argv[1:]
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=tempfile.gettempdir())
    args = parser.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)

    import bpy
    import bmesh
    import addon_utils

    for mod_name in ("MHW_Model_Editor-main", "mhw_physics_preview", "Modding-Toolkit-main"):
        res = addon_utils.enable(mod_name, default_set=True, persistent=False)
        assert res is not None, f"Failed to enable {mod_name}"

    agent_api = importlib.import_module("Modding-Toolkit-main.games.mhwi.agent_api")
    batch_export = importlib.import_module("Modding-Toolkit-main.games.mhwi.batch_export")

    # 1. Invalid collection -> pre_export_check returns JSON with ok=False
    bad_col = bpy.data.collections.new("TKBad.mod3")
    bpy.context.scene.collection.children.link(bad_col)
    bad_mesh = bpy.data.meshes.new("BadMesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bm.to_mesh(bad_mesh)
    bm.free()
    bad_obj = bpy.data.objects.new("BadNoMatNoUV", bad_mesh)
    bad_col.objects.link(bad_obj)

    chk_bad = agent_api.pre_export_check([("body", None, bad_col)])
    json.dumps(chk_bad)  # must be pure JSON
    assert chk_bad["ok"] is False and chk_bad["error_count"] > 0, chk_bad
    print(f"[PASS] 1. pre_export_check(bad): ok={chk_bad['ok']}, errors={chk_bad['error_count']}")

    # 2. Valid rigged cube with MhBone_000, UV, material, and 2 shape keys
    good_col = bpy.data.collections.new("TKGood.mod3")
    bpy.context.scene.collection.children.link(good_col)
    good_col["Mod3_Group_000"] = [0, 0, 0, 10]

    arm_data = bpy.data.armatures.new("TKArm")
    arm_obj = bpy.data.objects.new("TKArm", arm_data)
    good_col.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    bone = arm_data.edit_bones.new("MhBone_000")
    bone.head = (0.0, 0.0, 0.0)
    bone.tail = (0.0, 0.0, 1.0)
    bpy.ops.object.mode_set(mode="OBJECT")

    mesh = bpy.data.meshes.new("TKCubeData")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    uv_layer = bm.loops.layers.uv.new("UVMap")
    for f in bm.faces:
        for i, loop in enumerate(f.loops):
            loop[uv_layer].uv = (float(i % 2), float(i // 2))
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new("Group_0_Sub_0__BodyMat", mesh)
    good_col.objects.link(obj)
    obj.parent = arm_obj
    mod = obj.modifiers.new("Armature", "ARMATURE")
    mod.object = arm_obj
    vg = obj.vertex_groups.new(name="MhBone_000")
    vg.add(list(range(len(mesh.vertices))), 1.0, "REPLACE")

    obj.shape_key_add(name="Basis", from_mix=False)
    k1 = obj.shape_key_add(name="Key1", from_mix=False)
    for i, v in enumerate(k1.data):
        v.co.z += 0.25 if i % 2 == 0 else 0.05

    mrl3_col = bpy.data.collections.new("TKGood.mrl3")
    bpy.context.scene.collection.children.link(mrl3_col)
    mrl3_empty = bpy.data.objects.new("Mrl3 Material 00 (BodyMat)", None)
    mrl3_empty["~TYPE"] = "MHW_MRL3_MATERIAL"
    mrl3_empty.mhw_mrl3_material.materialName = "BodyMat"
    mrl3_col.objects.link(mrl3_empty)

    audit = agent_api.full_audit([("body", mrl3_col, good_col)], shape_normal_mode="SURFACE")
    json.dumps(audit)
    assert audit["modding_toolkit"]["ok"] is True, audit["modding_toolkit"]
    assert audit["model_editor"]["available"] is True, audit["model_editor"]
    me_rep = audit["model_editor"]["collections"][good_col.name]
    assert me_rep["ok"] is True and me_rep["shape_keys"]["version"] == 2, me_rep
    assert audit["physics_preview"]["available"] is True, audit["physics_preview"]
    # Test cube has no CTC chains, so physics_preview legitimately reports NO_CHAINS.
    pp_errors = [e.get("code") for e in audit["physics_preview"]["report"].get("errors", [])]
    assert pp_errors == ["NO_CHAINS"], pp_errors
    print(
        f"[PASS] 2. full_audit(good): tk_ok={audit['modding_toolkit']['ok']}, "
        f"me_ok={me_rep['ok']}, me_sk_v={me_rep['shape_keys']['version']}, "
        f"pp_avail={audit['physics_preview']['available']} (pp_errors={pp_errors})"
    )

    # 2b. Verify empty MRL3 collection still reports mesh_unmatched error
    chk_mismatch = agent_api.pre_export_check([("body", None, good_col)])
    assert chk_mismatch["ok"] is False and chk_mismatch["error_count"] >= 1, chk_mismatch
    print(f"[PASS] 2b. pre_export_check(mismatch): ok={chk_mismatch['ok']}, errors={chk_mismatch['error_count']}")

    # 3. export_piece with SURFACE v2 shape keys
    p_mod3 = os.path.join(args.out, "tk_piece.mod3")
    exp = agent_api.export_piece(
        mod3_collection=good_col.name,
        mod3_path=p_mod3,
        shape_normal_mode="SURFACE",
    )
    json.dumps(exp)
    assert exp["ok"] is True and os.path.isfile(p_mod3), exp
    sk = exp["outputs"][0]["report"]["shape_keys"]
    assert sk["version"] == 2 and sk["total_delta_rows"] > 0, sk
    print(f"[PASS] 3. export_piece: {os.path.getsize(p_mod3)} bytes, MHWKEYS v{sk['version']}, deltas={sk['total_delta_rows']}")

    # 4. batch_export._do_export_mod3 records structured report
    batch_export.clear_last_export_reports()
    p_batch = os.path.join(args.out, "tk_batch.mod3")
    batch_export._do_export_mod3(p_batch, good_col.name)
    reps = agent_api.get_last_batch_report()
    json.dumps(reps)
    assert len(reps) == 1 and reps[0]["type"] == "MOD3" and reps[0]["ok"] is True, reps
    assert "shape_keys" in reps[0]["report"], reps[0]
    print(f"[PASS] 4. batch_export._do_export_mod3 captured report with MHWKEYS telemetry")

    # 5. export_manifest (1 valid MOD3 + 1 missing collection)
    manifest = agent_api.export_manifest([
        {"mod3_collection": good_col.name, "mod3_path": os.path.join(args.out, "tk_man_ok.mod3"), "shape_normal_mode": "SURFACE"},
        {"mod3_collection": "__MISSING_COL__", "mod3_path": os.path.join(args.out, "tk_man_bad.mod3")},
    ])
    json.dumps(manifest)
    assert manifest["ok"] is False and manifest["total"] == 2 and manifest["succeeded"] == 1 and manifest["failed"] == 1, manifest
    print(f"[PASS] 5. export_manifest: total={manifest['total']}, succeeded={manifest['succeeded']}, failed={manifest['failed']}")


if __name__ == "__main__":
    main()
