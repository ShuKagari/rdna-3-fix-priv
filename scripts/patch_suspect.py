#!/usr/bin/env python3
"""Apply the two RDNA 3 hang fixes to Suspect Native idempotently.

1. SUSPECT_NATIVE_REZ_DEPTH / LARP_REZ_DEPTH in crates/suspect-shader/src/emit/lower.rs
   (default matches!(super::radeon(), Some(super::Radeon::Later)), OWN_DEPTH = [0xa565_0efa_ef27_41c6])
   plus registering both switches in crates/suspect-shader/src/lib.rs SWITCHES.
2. SUSPECT_NATIVE_PLAIN_RASTER_CABLES / LARP_PLAIN_RASTER_CABLES in
   native/crates/suspect-pc/src/render/pipelines.rs for mesh 0x38ad_582f_523f_d7cf.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def read_file(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def write_file(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected exactly 1 match for {label}, found {count}")
    return text.replace(old, new, 1)


def find_block_end(text: str, start_idx: int) -> int:
    brace = text.find("{", start_idx)
    if brace == -1:
        raise RuntimeError(f"Could not find opening brace after index {start_idx}")
    depth = 0
    i = brace
    while i < len(text):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise RuntimeError(f"Unclosed brace starting at index {brace}")


def patch_shader_switches(source_root: Path) -> str:
    path = source_root / "crates/suspect-shader/src/lib.rs"
    text = read_file(path)

    if '"SUSPECT_NATIVE_REZ_DEPTH"' in text:
        print("Suspect suspect-shader/src/lib.rs: SUSPECT_NATIVE_REZ_DEPTH already in SWITCHES; skipping.")
        return "skipped (already upstream)"

    match = re.search(
        r"(pub const SWITCHES:\s*&\[&str\]\s*=\s*&\[.*?)(^[ \t]*\];)",
        text,
        re.DOTALL | re.MULTILINE,
    )
    if not match:
        raise RuntimeError("Could not locate pub const SWITCHES in crates/suspect-shader/src/lib.rs")

    block = match.group(1)
    closing = match.group(2)
    indent = "    "
    entry_match = re.search(r'^([ \t]+)"SUSPECT_NATIVE_[^"]+",', block, re.MULTILINE)
    if entry_match:
        indent = entry_match.group(1)

    additions: list[str] = []
    if '"LARP_REZ_DEPTH"' not in block:
        additions.append(f'{indent}"LARP_REZ_DEPTH",\n')
    additions.append(f'{indent}"SUSPECT_NATIVE_REZ_DEPTH",\n')

    if not block.endswith("\n"):
        block += "\n"
    new_text = text[: match.start()] + block + "".join(additions) + closing + text[match.end() :]
    write_file(path, new_text)
    print("Suspect crates/suspect-shader/src/lib.rs: registered REZ_DEPTH switches in SWITCHES.")
    return "applied"


def patch_shader_lower(source_root: Path) -> str:
    path = source_root / "crates/suspect-shader/src/emit/lower.rs"
    text = read_file(path)

    if "SUSPECT_NATIVE_REZ_DEPTH" in text or "fn rez_depth(" in text:
        print("Suspect emit/lower.rs: rez_depth already present; skipping.")
        return "skipped (already upstream)"

    # 1. Add own_depth field to struct Lower<'a>.
    text = replace_once(
        text,
        "    mesh_counts: Option<(V, V)>,\n",
        "    mesh_counts: Option<(V, V)>,\n"
        "    /// [`rez_depth_on`]: the position input and the depth output.\n"
        "    own_depth: Option<(usize, usize)>,\n",
        "Lower::mesh_counts field",
    )

    # 2. Insert rez_depth_on, OWN_DEPTH, and rez_depth right after fn early_depth.
    ed_match = re.search(r"pub\(super\)\s+fn\s+early_depth\s*\(", text)
    if not ed_match:
        raise RuntimeError("Could not find pub(super) fn early_depth in Suspect emit/lower.rs")
    ed_end = find_block_end(text, ed_match.start())

    rez_helpers = """

/// `SUSPECT_NATIVE_REZ_DEPTH` / `LARP_REZ_DEPTH`: whether pixel programs the console tests with
/// "re-Z" and that kill pixels export their own depth (`SV_Position.z`, what the rasterizer
/// would have written).
///
/// Unset or empty: `matches!(super::radeon(), Some(super::Radeon::Later))`.
/// `0`/`off`: never. `1`/`on`: on every host.
fn rez_depth_on() -> bool {
    let set = std::env::var("SUSPECT_NATIVE_REZ_DEPTH")
        .ok()
        .filter(|v| !v.trim().is_empty())
        .or_else(|| std::env::var("LARP_REZ_DEPTH").ok())
        .unwrap_or_default();
    match set.trim().to_ascii_lowercase().as_str() {
        "" => matches!(super::radeon(), Some(super::Radeon::Later)),
        "0" | "off" | "false" | "no" | "none" => false,
        _ => true,
    }
}

/// Programs named in RDNA 3 hangs with the same dithered kill but without re-Z:
/// `PS_DeferredTextured_AlphaClip_8d8b5e7b` (docks and cargo ships).
const OWN_DEPTH: [u64; 1] = [0xa565_0efa_ef27_41c6];

/// Whether the stage data and outputs of a pixel program are those [`rez_depth_on`] is about:
/// it kills, the console re-tests it, it draws color and has no depth, stencil or mask of its own.
///
/// `hash`: a program of [`OWN_DEPTH`] does so at any order.
pub(super) fn rez_depth(io: &StageIo, outputs: &[SigElement], hash: u64) -> bool {
    // Z_EXPORT_ENABLE, STENCIL_TEST_VAL_EXPORT_ENABLE, STENCIL_OP_VAL_EXPORT_ENABLE,
    // MASK_EXPORT_ENABLE, DEPTH_BEFORE_SHADER.
    const NOT: u32 = 0b111 | 1 << 8 | 1 << 12;
    const KILL_ENABLE: u32 = 1 << 6;
    let StageIo::Ps { db_shader_control, .. } = io else {
        return false;
    };
    let z_order = db_shader_control >> 4 & 3;
    (z_order >= 2 || OWN_DEPTH.contains(&hash))
        && db_shader_control & KILL_ENABLE != 0
        && db_shader_control & NOT == 0
        && outputs.iter().any(|o| o.kind == 16)
        && !outputs.iter().any(|o| matches!(o.kind, 14 | 17 | 18 | 19 | 20))
}"""
    text = text[:ed_end] + rez_helpers + text[ed_end:]

    # 3. Declare SV_Position (if missing) and SV_Depth in Lower::new.
    text = replace_once(
        text,
        "        if !quad_mask && super::early_depth_on() && early_depth(&x.native.io, &x.outputs) {\n"
        "            s.flags |= flags::EARLY_DEPTH;\n"
        "        }\n",
        "        if !quad_mask && super::early_depth_on() && early_depth(&x.native.io, &x.outputs) {\n"
        "            s.flags |= flags::EARLY_DEPTH;\n"
        "        }\n"
        "        let mut own_depth = None;\n"
        "        if s.pixel && !quad_mask && rez_depth(&x.native.io, &x.outputs, super::by_hash::current_hash()) && rez_depth_on() {\n"
        "            let position = s.inputs.iter().position(|e| e.kind == 3).unwrap_or_else(|| {\n"
        "                // (in a row of its own after the program's)\n"
        "                let row = s.inputs.iter().filter_map(|e| e.row).map(|r| r + 1).max().unwrap_or(0);\n"
        "                s.inputs.push(SigElement {\n"
        '                    name: "SV_Position".into(),\n'
        "                    index: 0,\n"
        "                    kind: 3,\n"
        "                    comp: 9,\n"
        "                    interp: 4,\n"
        "                    row: Some(row),\n"
        "                    col: 0,\n"
        "                    cols: 4,\n"
        "                    usage: 0,\n"
        "                    half: false,\n"
        "                });\n"
        "                s.inputs.len() - 1\n"
        "            });\n"
        "            s.outputs.push(SigElement {\n"
        '                name: "SV_Depth".into(),\n'
        "                index: 0,\n"
        "                kind: 17,\n"
        "                comp: 9,\n"
        "                interp: 0,\n"
        "                row: None,\n"
        "                col: 0,\n"
        "                cols: 1,\n"
        "                usage: 0,\n"
        "                half: false,\n"
        "            });\n"
        "            own_depth = Some((position, s.outputs.len() - 1));\n"
        "        }\n",
        "Lower::new early_depth block",
    )

    # 4. Initialize own_depth in Lower::new struct literal.
    text = replace_once(
        text,
        "            mesh_counts: None,\n",
        "            mesh_counts: None,\n            own_depth,\n",
        "Lower::new mesh_counts initializer",
    )

    # 5. Emit SV_Depth beside the pixel shader's final export (e.done).
    text = replace_once(
        text,
        "        self.end_guarded(at, &[]);\n"
        "        self.emit_glass_smudge_store(b, i, guard)?;\n"
        "        Ok(())\n"
        "    }\n",
        "        self.end_guarded(at, &[]);\n"
        "        self.emit_glass_smudge_store(b, i, guard)?;\n"
        "        if e.done {\n"
        "            self.export_own_depth();\n"
        "        }\n"
        "        Ok(())\n"
        "    }\n\n"
        "    /// [`rez_depth_on`]: the rasterizer's depth as the program's own, beside its last export.\n"
        "    fn export_own_depth(&mut self) {\n"
        "        let Some((position, output)) = self.own_depth else {\n"
        "            return;\n"
        "        };\n"
        "        self.s.inputs[position].usage |= 1 << 2;\n"
        "        self.s.outputs[output].usage |= 1;\n"
        "        let (f32t, void) = (self.s.t.f32, self.s.t.void);\n"
        "        let zero = self.s.m.i32(0);\n"
        "        let args = [self.s.m.i32(position as u32), zero, self.s.m.i8(2), self.s.m.undef(self.s.t.i32)];\n"
        '        let depth = self.s.op(self.cur, "loadInput.f32", Attr::ReadNone, f32t, 4, &args);\n'
        "        let args = [self.s.m.i32(output as u32), zero, self.s.m.i8(0), depth];\n"
        '        self.s.op(self.cur, "storeOutput.f32", Attr::NoUnwind, void, 5, &args);\n'
        "    }\n",
        "Lower::export end",
    )

    unit_test = """
#[cfg(test)]
mod rez_depth_patch_tests {
    #[test]
    fn only_killing_color_programs_with_re_z_export_their_own_depth() {
        let output = |kind| super::SigElement {
            name: "x".into(),
            index: 0,
            kind,
            comp: 9,
            interp: 0,
            row: Some(0),
            col: 0,
            cols: 4,
            usage: 15,
            half: false,
        };
        let asks = |db_shader_control, kinds: &[u8]| {
            let io = super::StageIo::Ps {
                inputs: Vec::new(),
                input_addr: 0,
                db_shader_control,
                cb_shader_mask: 0,
                patches: Vec::new(),
            };
            super::rez_depth(&io, &kinds.iter().map(|&k| output(k)).collect::<Vec<_>>(), 0)
        };
        assert!(asks(0x70, &[16])); // EARLY_Z_THEN_RE_Z, kills
        assert!(asks(0x60, &[16])); // RE_Z, kills
        assert!(!asks(0x50, &[16])); // EARLY_Z_THEN_LATE_Z
        assert!(!asks(0x30, &[16])); // no kill
        assert!(!asks(0x1070, &[16])); // DEPTH_BEFORE_SHADER
        assert!(!asks(0x71, &[16, 17])); // depth output already
        assert!(!asks(0x70, &[16, 14])); // coverage mask
        assert!(!asks(0x70, &[])); // no color
        assert!(!super::rez_depth(&super::StageIo::None, &[output(16)], super::OWN_DEPTH[0]));
        let io = |db_shader_control| super::StageIo::Ps {
            inputs: Vec::new(),
            input_addr: 0,
            db_shader_control,
            cb_shader_mask: 0,
            patches: Vec::new(),
        };
        assert!(super::rez_depth(&io(0x50), &[output(16)], super::OWN_DEPTH[0]));
        assert!(!super::rez_depth(&io(0x10), &[output(16)], super::OWN_DEPTH[0]));
    }
}
"""
    text = text.rstrip("\n") + "\n" + unit_test

    write_file(path, text)
    print("Suspect crates/suspect-shader/src/emit/lower.rs: applied SUSPECT_NATIVE_REZ_DEPTH / export_own_depth.")
    return "applied"


def patch_native_pipelines(source_root: Path) -> str:
    path = source_root / "native/crates/suspect-pc/src/render/pipelines.rs"
    text = read_file(path)

    if (
        "SUSPECT_NATIVE_PLAIN_RASTER_CABLES" in text
        or "0x38ad_582f_523f_d7cf" in text
        or "plain_raster_cables" in text
    ):
        print("Suspect native pipelines.rs: plain_raster_cables already present; skipping.")
        return "skipped (already upstream)"

    text = replace_once(
        text,
        "        if spared.is_some() {\n"
        "            // (The same.)\n"
        '            name = compiled::name(name, b"masked targets held");\n'
        "        }\n",
        "        if spared.is_some() {\n"
        "            // (The same.)\n"
        '            name = compiled::name(name, b"masked targets held");\n'
        "        }\n"
        "        let plain_cables = plain_raster_cables(of.mesh)\n"
        "            && of.graphics.as_ref().is_some_and(|g| {\n"
        "                g.rasterizer.ConservativeRaster != D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF\n"
        "            });\n"
        "        if plain_cables {\n"
        '            name = compiled::name(name, b"plain raster cables");\n'
        "        }\n",
        "recipe plain_cables name tag",
    )

    text = replace_once(
        text,
        "graphics: of.graphics.as_ref().map(|g| self.state_of(g, spared.as_ref().unwrap_or(&g.blend), quad)), name, lasting",
        "graphics: of.graphics.as_ref().map(|g| self.state_of(g, spared.as_ref().unwrap_or(&g.blend), quad, plain_cables)), name, lasting",
        "recipe state_of call",
    )

    text = replace_once(
        text,
        "    fn state_of(&self, g: &Graphics, blended: &D3D12_BLEND_DESC, quad: bool) -> Graphics {\n"
        "        let mut targets = g.targets;\n"
        "        for f in &mut targets.RTFormats {\n"
        "            *f = self.formats.target(*f);\n"
        "        }\n"
        "        let wide = super::depth16::changes(g.depth_format.0 as u32);\n"
        "        let mut rasterizer = g.rasterizer;\n"
        "        if wide {\n"
        "            rasterizer.DepthBias = super::depth16::bias(rasterizer.DepthBias);\n"
        "        }\n",
        "    fn state_of(&self, g: &Graphics, blended: &D3D12_BLEND_DESC, quad: bool, plain_cables: bool) -> Graphics {\n"
        "        let mut targets = g.targets;\n"
        "        for f in &mut targets.RTFormats {\n"
        "            *f = self.formats.target(*f);\n"
        "        }\n"
        "        let wide = super::depth16::changes(g.depth_format.0 as u32);\n"
        "        let mut rasterizer = g.rasterizer;\n"
        "        if wide {\n"
        "            rasterizer.DepthBias = super::depth16::bias(rasterizer.DepthBias);\n"
        "        }\n"
        "        {\n"
        "            static POLICY_SAID: std::sync::Once = std::sync::Once::new();\n"
        "            POLICY_SAID.call_once(|| {\n"
        "                let rez_val = std::env::var(\"SUSPECT_NATIVE_REZ_DEPTH\")\n"
        "                    .ok()\n"
        "                    .filter(|v| !v.trim().is_empty())\n"
        "                    .or_else(|| std::env::var(\"LARP_REZ_DEPTH\").ok())\n"
        "                    .unwrap_or_default();\n"
        "                let rez = match rez_val.trim().to_ascii_lowercase().as_str() {\n"
        "                    \"\" => (card::is_rdna3() || card::radeon() == Some(card::Radeon::Rdna3)) && !crate::panels::on_wine(),\n"
        "                    \"0\" | \"off\" | \"false\" | \"no\" | \"none\" => false,\n"
        "                    _ => true,\n"
        "                };\n"
        "                let cables_val = std::env::var(\"SUSPECT_NATIVE_PLAIN_RASTER_CABLES\")\n"
        "                    .ok()\n"
        "                    .filter(|v| !v.trim().is_empty())\n"
        "                    .or_else(|| std::env::var(\"LARP_PLAIN_RASTER_CABLES\").ok());\n"
        "                let cables = match cables_val.as_deref().map(|v| v.trim().to_ascii_lowercase()).as_deref() {\n"
        "                    Some(\"0\" | \"off\" | \"false\" | \"no\") => false,\n"
        "                    Some(\"1\" | \"on\" | \"true\" | \"yes\") => true,\n"
        "                    _ => (card::is_rdna3() || card::radeon() == Some(card::Radeon::Rdna3)) && !crate::panels::on_wine(),\n"
        "                };\n"
        "                tracing::info!(rez_depth = rez, plain_raster_cables = cables, \"RDNA 3 hang fixes policy\");\n"
        "            });\n"
        "        }\n"
        "        if plain_cables {\n"
        "            static SAID: std::sync::Once = std::sync::Once::new();\n"
        "            SAID.call_once(|| {\n"
        '                tracing::info!("cables: drawn without conservative rasterization (SUSPECT_NATIVE_PLAIN_RASTER_CABLES=0 keeps it)");\n'
        "            });\n"
        "            rasterizer.ConservativeRaster = D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF;\n"
        "        }\n",
        "state_of definition",
    )

    helper = """
const CABLE_MESH: u64 = 0x38ad_582f_523f_d7cf;

/// `SUSPECT_NATIVE_PLAIN_RASTER_CABLES` / `LARP_PLAIN_RASTER_CABLES`: draw `VS_Cable`
/// without conservative rasterization on native RDNA 3.
fn plain_raster_cables(mesh: Option<u64>) -> bool {
    if mesh != Some(CABLE_MESH) {
        return false;
    }
    let val = std::env::var("SUSPECT_NATIVE_PLAIN_RASTER_CABLES")
        .ok()
        .filter(|v| !v.trim().is_empty())
        .or_else(|| std::env::var("LARP_PLAIN_RASTER_CABLES").ok());
    match val
        .as_deref()
        .map(|v| v.trim().to_ascii_lowercase())
        .as_deref()
    {
        Some("0" | "off" | "false" | "no") => false,
        Some("1" | "on" | "true" | "yes") => true,
        _ => (card::is_rdna3() || card::radeon() == Some(card::Radeon::Rdna3)) && !crate::panels::on_wine(),
    }
}
"""
    text = text.rstrip("\n") + "\n" + helper
    write_file(path, text)
    print("Suspect native/crates/suspect-pc/src/render/pipelines.rs: applied plain_raster_cables.")
    return "applied"


def verify(source_root: Path) -> None:
    lib_rs = read_file(source_root / "crates/suspect-shader/src/lib.rs")
    lower_rs = read_file(source_root / "crates/suspect-shader/src/emit/lower.rs")
    pipes_rs = read_file(source_root / "native/crates/suspect-pc/src/render/pipelines.rs")
    assert "SUSPECT_NATIVE_REZ_DEPTH" in lib_rs, "Missing SUSPECT_NATIVE_REZ_DEPTH in suspect-shader/src/lib.rs"
    for tok in ("SUSPECT_NATIVE_REZ_DEPTH", "LARP_REZ_DEPTH", "0xa565_0efa_ef27_41c6", "export_own_depth"):
        assert tok in lower_rs, f"Missing {tok} in suspect-shader emit/lower.rs"
    for tok in ("SUSPECT_NATIVE_PLAIN_RASTER_CABLES", "LARP_PLAIN_RASTER_CABLES", "0x38ad_582f_523f_d7cf"):
        assert tok in pipes_rs, f"Missing {tok} in suspect-pc render/pipelines.rs"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("--summary-out", type=Path)
    args = parser.parse_args()

    source_root = args.source_dir.resolve()
    if not (source_root / "Cargo.toml").is_file() or not (source_root / "native/Cargo.toml").is_file():
        raise RuntimeError(f"{source_root} does not look like a Suspect Native source tree")

    summary = {
        "shader_lib_switches": patch_shader_switches(source_root),
        "shader_emit_lower_rez_depth": patch_shader_lower(source_root),
        "native_pipelines_plain_raster_cables": patch_native_pipelines(source_root),
    }
    verify(source_root)

    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
