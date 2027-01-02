#!/usr/bin/env python3
"""Apply the two RDNA 3 hang fixes to Tequila idempotently.

1. LARP_REZ_DEPTH: export SV_Depth = SV_Position.z on discarding re-Z pixel shaders
   plus 0xa565_0efa_ef27_41c6 on native Windows RDNA 3 (explicit PCI ID list).
2. LARP_PLAIN_RASTER_CABLES: disable conservative rasterization on mesh
   0x38ad_582f_523f_d7cf on native Windows RDNA 3 (both native and classic paths).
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


def patch_emit_mod(repo: Path) -> tuple[str, bool]:
    mod_path = repo / "crates/larp-shader/src/emit/mod.rs"
    key_path = repo / "crates/larp-shader/src/emit/key.rs"
    mod_text = read_file(mod_path)
    key_text = read_file(key_path) if key_path.is_file() else ""

    status_parts: list[str] = []

    if '"LARP_REZ_DEPTH"' in mod_text or '"LARP_REZ_DEPTH"' in key_text:
        print("Tequila emit/mod.rs: LARP_REZ_DEPTH already present; skipping.")
        switch_applied = False
    else:
        target_path = key_path if "pub const LATER_SWITCHES" in key_text else mod_path
        target_text = key_text if target_path == key_path else mod_text

        match = re.search(
            r"(pub const LATER_SWITCHES:\s*&\[&str\]\s*=\s*&\[.*?)(^[ \t]*\];)",
            target_text,
            re.DOTALL | re.MULTILINE,
        )
        if not match:
            raise RuntimeError(f"Could not locate LATER_SWITCHES in {target_path}")

        block = match.group(1)
        closing = match.group(2)
        indent = "        " if closing.startswith("    ") else "    "
        entry_match = re.search(r'^([ \t]+)"LARP_[^"]+",', block, re.MULTILINE)
        if entry_match:
            indent = entry_match.group(1)

        if not block.endswith("\n"):
            block += "\n"
        new_text = (
            target_text[: match.start()]
            + block
            + f'{indent}"LARP_REZ_DEPTH",\n'
            + closing
            + target_text[match.end() :]
        )
        write_file(target_path, new_text)
        if target_path == mod_path:
            mod_text = new_text
        else:
            key_text = new_text
        print(f"Tequila {target_path.relative_to(repo)}: added LARP_REZ_DEPTH to LATER_SWITCHES.")
        switch_applied = True
        status_parts.append("applied LARP_REZ_DEPTH")

    has_rdna3_fact = bool(re.search(r"pub\s+rdna3\s*:\s*bool\b", mod_text + "\n" + key_text))
    if not has_rdna3_fact and "pub struct TranslatorFacts" in mod_text:
        mod_text = replace_once(
            mod_text,
            "static RX_9000: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);\n",
            "static RX_9000: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);\n"
            "static RDNA3: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);\n\n"
            "/// Whether a PCI vendor/device pair is an AMD RDNA 3 / 3.5 (RX 7000 / APU) adapter.\n"
            "pub fn rdna3_device(vendor: u32, device: u32) -> bool {\n"
            "    vendor == 0x1002 && matches!(device, 0x73f0 | 0x7440..=0x749f | 0x15bf | 0x15c8 | 0x1900 | 0x150e | 0x1586 | 0x1114)\n"
            "}\n\n"
            "/// Whether [`set_host_rx_9000`] selected an RDNA 3 (RX 7000) adapter.\n"
            "pub fn host_is_rdna3() -> bool {\n"
            "    RDNA3.load(std::sync::atomic::Ordering::Relaxed)\n"
            "}\n",
            "RX_9000 atomic",
        )
        mod_text = replace_once(
            mod_text,
            "pub fn set_host_rx_9000(vendor: u32, device: u32) -> bool {\n"
            "    let selected = rx_9000_device(vendor, device);\n"
            "    RX_9000.store(selected, std::sync::atomic::Ordering::Relaxed);\n"
            "    selected\n"
            "}\n",
            "pub fn set_host_rx_9000(vendor: u32, device: u32) -> bool {\n"
            "    let selected = rx_9000_device(vendor, device);\n"
            "    RX_9000.store(selected, std::sync::atomic::Ordering::Relaxed);\n"
            "    RDNA3.store(rdna3_device(vendor, device), std::sync::atomic::Ordering::Relaxed);\n"
            "    selected\n"
            "}\n",
            "set_host_rx_9000",
        )
        mod_text = replace_once(
            mod_text,
            "        pub rdna2: bool,\n        pub rx9000: bool,\n",
            "        pub rdna2: bool,\n        pub rdna3: bool,\n        pub rx9000: bool,\n",
            "TranslatorFacts::rdna3 field",
        )
        mod_text = replace_once(
            mod_text,
            "            rdna2: super::lower::host_is_rdna2(),\n"
            "            rx9000: super::host_rx_9000(),\n",
            "            rdna2: super::lower::host_is_rdna2(),\n"
            "            rdna3: super::host_is_rdna3(),\n"
            "            rx9000: super::host_rx_9000(),\n",
            "translator_facts rdna3 init",
        )
        mod_text = replace_once(
            mod_text,
            "                rdna2,\n                rx9000,\n",
            "                rdna2,\n                rdna3,\n                rx9000,\n",
            "EffectiveSettings::encode destructuring",
        )
        mod_text = replace_once(
            mod_text,
            "out.extend([amd, wine, rdna2, rx9000, nvidia, blackwell, native_16bit].map(|v| u8::from(*v)));",
            "out.extend([amd, wine, rdna2, rdna3, rx9000, nvidia, blackwell, native_16bit].map(|v| u8::from(*v)));",
            "EffectiveSettings::encode array",
        )
        mod_text = replace_once(
            mod_text,
            "            TranslatorFacts { rdna2: !facts.rdna2, ..facts },\n"
            "            TranslatorFacts { rx9000: !facts.rx9000, ..facts },\n",
            "            TranslatorFacts { rdna2: !facts.rdna2, ..facts },\n"
            "            TranslatorFacts { rdna3: !facts.rdna3, ..facts },\n"
            "            TranslatorFacts { rx9000: !facts.rx9000, ..facts },\n",
            "TranslatorFacts key test mutation",
        )
        write_file(mod_path, mod_text)
        has_rdna3_fact = True
        print("Tequila crates/larp-shader/src/emit/mod.rs: added explicit RDNA 3 PCI ID tracking (TranslatorFacts::rdna3).")
        status_parts.append("applied rdna3")

    if not status_parts:
        return "skipped (already upstream)", has_rdna3_fact
    return "applied" if switch_applied and len(status_parts) == 1 else ", ".join(status_parts), has_rdna3_fact


def patch_emit_lower(repo: Path, has_rdna3_fact: bool) -> str:
    path = repo / "crates/larp-shader/src/emit/lower.rs"
    text = read_file(path)

    if "LARP_REZ_DEPTH" in text or "fn rez_depth(" in text:
        print("Tequila emit/lower.rs: rez_depth already present; skipping.")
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

    # 2. Insert rez_depth_on, OWN_DEPTH, and rez_depth immediately after fn early_depth.
    ed_match = re.search(r"pub\(super\)\s+fn\s+early_depth\s*\(", text)
    if not ed_match:
        raise RuntimeError("Could not find pub(super) fn early_depth in Tequila emit/lower.rs")
    ed_end = find_block_end(text, ed_match.start())

    if has_rdna3_fact:
        default_expr = "facts.rdna3 && !facts.wine"
    else:
        default_expr = "facts.amd && !facts.wine && !facts.rdna2 && !facts.rx9000"

    rez_helpers = f"""

/// `LARP_REZ_DEPTH`: whether pixel programs the console tests with "re-Z" and that kill pixels
/// export their own depth (`SV_Position.z`, what the rasterizer would have written).
///
/// Unset or empty: on native RDNA 3. `0`/`off`: never. `1`/`on`: on every host.
fn rez_depth_on() -> bool {{
    let set = std::env::var("LARP_REZ_DEPTH").unwrap_or_default();
    match set.trim().to_ascii_lowercase().as_str() {{
        "" => {{
            let facts = super::translator_facts();
            {default_expr}
        }}
        "0" | "off" | "false" | "no" | "none" => false,
        _ => true,
    }}
}}

/// Programs named in RDNA 3 hangs with the same dithered kill but without re-Z:
/// `PS_DeferredTextured_AlphaClip_8d8b5e7b` (docks and cargo ships).
const OWN_DEPTH: [u64; 1] = [0xa565_0efa_ef27_41c6];

/// Whether the stage data and outputs of a pixel program are those [`rez_depth_on`] is about:
/// it kills, the console re-tests it, it draws color and has no depth, stencil or mask of its own.
///
/// `hash`: a program of [`OWN_DEPTH`] does so at any order.
pub(super) fn rez_depth(io: &StageIo, outputs: &[SigElement], hash: u64) -> bool {{
    // Z_EXPORT_ENABLE, STENCIL_TEST_VAL_EXPORT_ENABLE, STENCIL_OP_VAL_EXPORT_ENABLE,
    // MASK_EXPORT_ENABLE, DEPTH_BEFORE_SHADER.
    const NOT: u32 = 0b111 | 1 << 8 | 1 << 12;
    const KILL_ENABLE: u32 = 1 << 6;
    let StageIo::Ps {{ db_shader_control, .. }} = io else {{
        return false;
    }};
    let z_order = db_shader_control >> 4 & 3;
    (z_order >= 2 || OWN_DEPTH.contains(&hash))
        && db_shader_control & KILL_ENABLE != 0
        && db_shader_control & NOT == 0
        && outputs.iter().any(|o| o.kind == 16)
        && !outputs.iter().any(|o| matches!(o.kind, 14 | 17 | 18 | 19 | 20))
}}"""
    text = text[:ed_end] + rez_helpers + text[ed_end:]

    # 3. Declare SV_Position (if missing) and SV_Depth in Lower::new.
    text = replace_once(
        text,
        "        if !quad_mask && early_depth(&x.native.io, &x.outputs) {\n"
        "            s.flags |= flags::EARLY_DEPTH;\n"
        "        }\n",
        "        if !quad_mask && early_depth(&x.native.io, &x.outputs) {\n"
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
        "        Ok(())\n"
        "    }\n\n"
        "    /// Mesh: `exp prim` as the lane's primitive. Bit 31 culls it (all\n",
        "        self.end_guarded(at, &[]);\n"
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
        "    }\n\n"
        "    /// Mesh: `exp prim` as the lane's primitive. Bit 31 culls it (all\n",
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
    print("Tequila crates/larp-shader/src/emit/lower.rs: applied LARP_REZ_DEPTH / export_own_depth.")
    return "applied"


def patch_native_pipelines(repo: Path) -> str:
    path = repo / "native/crates/tequila-pc/src/render/pipelines.rs"
    text = read_file(path)

    if (
        "LARP_PLAIN_RASTER_CABLES" in text
        or "0x38ad_582f_523f_d7cf" in text
        or "plain_raster_cables" in text
    ):
        print("Tequila native pipelines.rs: plain_raster_cables already present; skipping.")
        return "skipped (already upstream)"

    # Update both callers of state_of to pass of.mesh.
    text = replace_once(
        text,
        "let graphics = of.graphics.as_ref().map(|g| self.state_of(g, quad, listed));",
        "let graphics = of.graphics.as_ref().map(|g| self.state_of(g, quad, listed, of.mesh));",
        "recipe_with state_of caller",
    )
    text = replace_once(
        text,
        "graphics: of.graphics.as_ref().map(|g| s.state_of(g, quad, listed)), listed,",
        "graphics: of.graphics.as_ref().map(|g| s.state_of(g, quad, listed, of.mesh)), listed,",
        "keep_told state_of caller",
    )

    old_state_of = (
        "    /// The engine's state as the card takes it. `listed`: without the depth bias.\n"
        "    fn state_of(&self, g: &Graphics, quad: bool, listed: bool) -> Graphics {\n"
        "        let mut targets = g.targets;\n"
        "        for f in &mut targets.RTFormats {\n"
        "            *f = self.formats.target(*f);\n"
        "        }\n"
        "        let mut state = g.clone();\n"
        "        for input in &mut state.inputs {\n"
        "            input.format = plain(input.format);\n"
        "        }\n"
        "        let biased = D3D12_RASTERIZER_DESC { DepthBias: depth_bias(g.depth_format, g.rasterizer.DepthBias), ..g.rasterizer };\n"
        "        Graphics {\n"
        "            blend: blend(&g.blend, &g.targets),\n"
        "            sample_mask: if quad { u32::MAX } else { g.sample_mask },\n"
        "            topology: if matches!(g.topology, TOPOLOGY_RECTANGLES | TOPOLOGY_QUADS) { D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE.0 } else { g.topology },\n"
        "            targets,\n"
        "            rasterizer: if listed { list_bias::without(biased) } else { biased },\n"
        "            depth_format: plain(g.depth_format),\n"
        "            ..state\n"
        "        }\n"
        "    }\n"
    )
    new_state_of = (
        "    /// The engine's state as the card takes it. `listed`: without the depth bias.\n"
        "    fn state_of(&self, g: &Graphics, quad: bool, listed: bool, mesh: Option<u64>) -> Graphics {\n"
        "        let mut targets = g.targets;\n"
        "        for f in &mut targets.RTFormats {\n"
        "            *f = self.formats.target(*f);\n"
        "        }\n"
        "        let mut state = g.clone();\n"
        "        for input in &mut state.inputs {\n"
        "            input.format = plain(input.format);\n"
        "        }\n"
        "        let biased = D3D12_RASTERIZER_DESC { DepthBias: depth_bias(g.depth_format, g.rasterizer.DepthBias), ..g.rasterizer };\n"
        "        let mut rasterizer = if listed { list_bias::without(biased) } else { biased };\n"
        "        {\n"
        "            static POLICY_SAID: std::sync::Once = std::sync::Once::new();\n"
        "            POLICY_SAID.call_once(|| {\n"
        "                let rez = match std::env::var(\"LARP_REZ_DEPTH\").ok().as_deref().map(|v| v.trim().to_ascii_lowercase()).as_deref() {\n"
        "                    None | Some(\"\") => super::card::radeon() == Some(super::card::Radeon::Rdna3) && !crate::panels::f1::base::rig::on_wine(),\n"
        "                    Some(\"0\" | \"off\" | \"false\" | \"no\" | \"none\") => false,\n"
        "                    Some(_) => true,\n"
        "                };\n"
        "                let cables = match std::env::var(\"LARP_PLAIN_RASTER_CABLES\").ok().as_deref().map(|v| v.trim().to_ascii_lowercase()).as_deref() {\n"
        "                    Some(\"0\" | \"off\" | \"false\" | \"no\") => false,\n"
        "                    Some(\"1\" | \"on\" | \"true\" | \"yes\") => true,\n"
        "                    _ => super::card::radeon() == Some(super::card::Radeon::Rdna3) && !crate::panels::f1::base::rig::on_wine(),\n"
        "                };\n"
        "                tracing::info!(rez_depth = rez, plain_raster_cables = cables, \"RDNA 3 hang fixes policy\");\n"
        "            });\n"
        "        }\n"
        "        if plain_raster_cables(mesh) && rasterizer.ConservativeRaster != D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF {\n"
        "            static SAID: std::sync::Once = std::sync::Once::new();\n"
        "            SAID.call_once(|| {\n"
        '                tracing::info!("cables: drawn without conservative rasterization (LARP_PLAIN_RASTER_CABLES=0 keeps it)");\n'
        "            });\n"
        "            rasterizer.ConservativeRaster = D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF;\n"
        "        }\n"
        "        Graphics {\n"
        "            blend: blend(&g.blend, &g.targets),\n"
        "            sample_mask: if quad { u32::MAX } else { g.sample_mask },\n"
        "            topology: if matches!(g.topology, TOPOLOGY_RECTANGLES | TOPOLOGY_QUADS) { D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE.0 } else { g.topology },\n"
        "            targets,\n"
        "            rasterizer,\n"
        "            depth_format: plain(g.depth_format),\n"
        "            ..state\n"
        "        }\n"
        "    }\n"
    )
    text = replace_once(text, old_state_of, new_state_of, "Shared::state_of")

    # Keep on-disk PSO key distinct when conservative rasterization is stripped for cables.
    text = replace_once(
        text,
        "    } = if listed { list_bias::without(*rasterizer) } else { *rasterizer };\n",
        "    } = {\n"
        "        let mut r = if listed { list_bias::without(*rasterizer) } else { *rasterizer };\n"
        "        if plain_raster_cables(*mesh) {\n"
        "            r.ConservativeRaster = D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF;\n"
        "        }\n"
        "        r\n"
        "    };\n",
        "write_key rasterizer",
    )

    helper = """
const CABLE_MESH: u64 = 0x38ad_582f_523f_d7cf;

/// `LARP_PLAIN_RASTER_CABLES`: draw `VS_Cable` without conservative rasterization on native RDNA 3.
fn plain_raster_cables(mesh: Option<u64>) -> bool {
    if mesh != Some(CABLE_MESH) {
        return false;
    }
    match std::env::var("LARP_PLAIN_RASTER_CABLES")
        .ok()
        .as_deref()
        .map(|v| v.trim().to_ascii_lowercase())
        .as_deref()
    {
        Some("0" | "off" | "false" | "no") => false,
        Some("1" | "on" | "true" | "yes") => true,
        _ => super::card::radeon() == Some(super::card::Radeon::Rdna3) && !crate::panels::f1::base::rig::on_wine(),
    }
}
"""
    text = text.rstrip("\n") + "\n" + helper
    write_file(path, text)
    print("Tequila native/crates/tequila-pc/src/render/pipelines.rs: applied plain_raster_cables.")
    return "applied"


def patch_host_pipeline(repo: Path, has_rdna3_fact: bool) -> str:
    path = repo / "crates/larp-gpu/src/pipeline/host.rs"
    text = read_file(path)

    if (
        "LARP_PLAIN_RASTER_CABLES" in text
        or "38ad582f523fd7cf" in text
        or "fn plain_raster(" in text
    ):
        print("Tequila crates/larp-gpu/src/pipeline/host.rs: plain_raster already present; skipping.")
        return "skipped (already upstream)"

    if has_rdna3_fact:
        default_expr = "facts.rdna3 && !facts.wine"
    else:
        default_expr = "facts.amd && !facts.wine && !facts.rdna2 && !facts.rx9000"

    helper = f"""
/// `LARP_PLAIN_RASTER_CABLES`: whether a mesh program's pipelines leave conservative rasterization out.
fn plain_raster_cables(mesh: &str) -> bool {{
    if !mesh.eq_ignore_ascii_case("38ad582f523fd7cf") {{
        return false;
    }}
    match std::env::var("LARP_PLAIN_RASTER_CABLES")
        .ok()
        .as_deref()
        .map(|v| v.trim().to_ascii_lowercase())
        .as_deref()
    {{
        Some("0" | "off" | "false" | "no") => false,
        Some("1" | "on" | "true" | "yes") => true,
        _ => {{
            let facts = larp_shader::emit::translator_facts();
            {default_expr}
        }}
    }}
}}
"""

    text = replace_once(
        text,
        "impl GraphicsState {\n"
        "    /// The rasterizer and the depth format may come in either order.\n"
        "    fn scale_bias(&mut self) {\n"
        "        self.rasterizer.DepthBias =\n"
        "            if self.d16 && d16_bias_on() { d16_bias(self.title_bias) } else { self.title_bias };\n"
        "    }\n"
        "}\n",
        helper
        + "\n"
        "impl GraphicsState {\n"
        "    /// The rasterizer and the depth format may come in either order.\n"
        "    fn scale_bias(&mut self) {\n"
        "        self.rasterizer.DepthBias =\n"
        "            if self.d16 && d16_bias_on() { d16_bias(self.title_bias) } else { self.title_bias };\n"
        "    }\n\n"
        "    /// The same state without conservative rasterization, for a mesh pipeline\n"
        "    /// (`plain_raster_cables`); `None` where it is off already.\n"
        "    fn plain_raster(&self) -> Option<GraphicsState> {\n"
        "        if self.rasterizer.ConservativeRaster == D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF {\n"
        "            return None;\n"
        "        }\n"
        "        Some(GraphicsState {\n"
        "            blend: self.blend,\n"
        "            sample_mask: self.sample_mask,\n"
        "            rasterizer: D3D12_RASTERIZER_DESC {\n"
        "                ConservativeRaster: D3D12_CONSERVATIVE_RASTERIZATION_MODE_OFF,\n"
        "                ..self.rasterizer\n"
        "            },\n"
        "            title_bias: self.title_bias,\n"
        "            d16: self.d16,\n"
        "            depth: self.depth,\n"
        "            depth_bounds: self.depth_bounds,\n"
        "            // A mesh pipeline has no input layout.\n"
        "            inputs: Vec::new(),\n"
        "            names: Vec::new(),\n"
        "            strip_cut: self.strip_cut,\n"
        "            topology: self.topology,\n"
        "            targets: self.targets,\n"
        "            depth_format: self.depth_format,\n"
        "            samples: self.samples,\n"
        "        })\n"
        "    }\n"
        "}\n",
        "impl GraphicsState scale_bias",
    )

    text = replace_once(
        text,
        "    pub(crate) fn new(shaders: &[Arc<Shader>], g: Option<&GraphicsState>, quad: bool) -> Option<HostPipeline> {\n",
        "    pub(crate) fn new(shaders: &[Arc<Shader>], g: Option<&GraphicsState>, quad: bool) -> Option<HostPipeline> {\n"
        "        // Here and not in `build`: what `build` makes and names stays the same for every state.\n"
        "        let plain = g.filter(|_| {\n"
        '            shaders.iter().any(|s| s.stage == "mesh" && plain_raster_cables(&s.hash))\n'
        "        });\n"
        "        let plain = plain.and_then(GraphicsState::plain_raster);\n"
        "        if plain.is_some() {\n"
        "            static SAID: std::sync::Once = std::sync::Once::new();\n"
        "            SAID.call_once(|| {\n"
        '                tracing::info!("cables: drawn without conservative rasterization (LARP_PLAIN_RASTER_CABLES=0 keeps it)");\n'
        "            });\n"
        "        }\n"
        "        let g = plain.as_ref().or(g);\n",
        "HostPipeline::new",
    )

    write_file(path, text)
    print("Tequila crates/larp-gpu/src/pipeline/host.rs: applied plain_raster.")
    return "applied"


def verify(repo: Path) -> None:
    mod_rs = read_file(repo / "crates/larp-shader/src/emit/mod.rs")
    key_path = repo / "crates/larp-shader/src/emit/key.rs"
    key_rs = read_file(key_path) if key_path.is_file() else ""
    lower_rs = read_file(repo / "crates/larp-shader/src/emit/lower.rs")
    pipes_rs = read_file(repo / "native/crates/tequila-pc/src/render/pipelines.rs")
    host_rs = read_file(repo / "crates/larp-gpu/src/pipeline/host.rs")

    assert "LARP_REZ_DEPTH" in (mod_rs + key_rs), "Missing LARP_REZ_DEPTH in emit/mod.rs or key.rs"
    assert re.search(r"pub\s+rdna3\s*:\s*bool\b", mod_rs + key_rs), "Missing TranslatorFacts::rdna3"
    for tok in ("LARP_REZ_DEPTH", "0xa565_0efa_ef27_41c6", "export_own_depth"):
        assert tok in lower_rs, f"Missing {tok} in emit/lower.rs"
    for tok in ("plain_raster_cables", "0x38ad_582f_523f_d7cf"):
        assert tok in pipes_rs, f"Missing {tok} in native pipelines.rs"
    for tok in ("plain_raster", "38ad582f523fd7cf"):
        assert tok in host_rs, f"Missing {tok} in larp-gpu host.rs"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo_dir", type=Path)
    parser.add_argument("--summary-out", type=Path)
    args = parser.parse_args()

    repo = args.repo_dir.resolve()
    if not (repo / "Cargo.toml").is_file():
        raise RuntimeError(f"{repo} does not look like a Tequila checkout")

    mod_status, has_rdna3_fact = patch_emit_mod(repo)
    summary = {
        "shader_emit_mod_later_switches": mod_status,
        "shader_emit_lower_rez_depth": patch_emit_lower(repo, has_rdna3_fact),
        "native_pipelines_plain_raster_cables": patch_native_pipelines(repo),
        "classic_host_pipeline_plain_raster": patch_host_pipeline(repo, has_rdna3_fact),
    }
    verify(repo)

    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
