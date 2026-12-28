# Delivery and acceptance

Start with the editable source and the receiving application named by the project. A Web
configurator may consume a model factory directly. A game asset may require an editable DCC
scene and a separate runtime file. Use the sections that apply to that contract. Collection
names, Python helpers and .blend examples below belong to the bundled Blender workflow.

Contents
1. Naming and file organisation
2. Texture contract
3. Budgets and LOD policy
4. Review scene and acceptance checklist
5. Delivery and receiver checks, with a Blender example

## 1. Naming and file organisation

Prefixes: `CH_` character, `CR_` creature, `AR_` architecture, `VH_` vehicle, `PR_` prop,
`WP_` weapon, `EN_` environment. Asset name after the prefix in PascalCase. Parts as
`<Asset>_<Part>_LOD<n>` (`CH_Knight_Body_LOD0`, `VH_Buggy_Wheel_FL_LOD0`). Bones `DEF-<name>.L`.
Sockets `SOCKET_<role>`. Colliders `COL_<part>`. Boolean cutters `CUT_<part>`. Reference
objects `REF_<thing>`. No `.001` suffixes in any delivery; validate.py warns on them.

Collections in the master file (init_master.py creates them):

```text
REF        measurements, reference images, axis marker, calibration proxies, game camera
HIGH       sculpt and high-resolution surfaces, never exported
LOW        final deforming and rigid render meshes, all LOD levels
RIG_CTRL   animator controls and constraints, never exported
RIG_DEF    deformation skeleton
COLLISION  simple closed proxies, COL_ prefix
SOCKETS    attachment empties, SOCKET_ prefix
EXPORT     optional prepared delivery copies when the LOW masters must stay non-destructive
```

Example layout for a script-built asset with baked materials:

```text
CH_Knight/
  CH_Knight_master.blend        non-destructive master
  CH_Knight_baked.blend         delivery copy written by bake_maps.py --save
  asset-brief.md                reference measurements and delivery assumptions
  ref/                          reference images as supplied
  build/                        re-runnable bpy build scripts
  review/                       renders, compare sheets, validate.json
  textures/                     baked map masters
  exports/                      .glb or .fbx, asset-manifest.json, animation-contract.json
```

Keep negative and mirrored scale out of every hierarchy. Apply object scale and rotation on
delivery meshes before binding. Retain the non-destructive master and apply modifiers only on
the delivery copy.

## 2. Texture contract

Default set per material: base colour (sRGB), tangent-space normal (Non-Color, OpenGL +Y green;
flip green for DirectX engines and record it), roughness (Non-Color), metallic (Non-Color, only
where the material has metal), ambient occlusion (Non-Color, optional), emissive (sRGB, only where
needed). Document colour space per map and the normal convention in the manifest. Define any
packed layout (ORM, MRA) explicitly per engine; there is no universal packing. Keep unpacked
masters so repacking is lossless. Never bake directional lighting into base colour.

Texel density: one policy per asset family, stated in px per metre (a 2k map covering a 1.8 m
character is roughly 1100 px/m). Unique space for faces, focal costume areas and hero surfaces;
trims and tiles for repeated edges and large surfaces; atlases for small props. Inspect padding at
the lowest useful mip, not only at full resolution. Test opaque or masked solutions before large
overlapping transparency.

Starting bake settings are cage extrusion around 1 percent of asset height, ray distance about
2 to 3 percent and margin 16 px at 2k. Adjust for clearance and the target texture mip levels.
Bake by named group where projections cross onto neighbours (teeth, layered garments). Inspect
normal bakes under a moving light, especially hard edges and UV seams. [Blender Cycles baking
guide](https://docs.blender.org/manual/en/latest/render/cycles/baking.html).

## 3. Budgets and LOD policy

Pick a target device and frame budget before finalising density; a desktop 60 fps target gives
16.7 ms for everything, not for meshes alone. These are starting planning ranges, not
measurements or guarantees:

| Asset class | LOD0 tris | LOD1 / LOD2 | Textures | Material groups |
| --- | --- | --- | --- | --- |
| Hero character | 60 to 100k | 15 to 30k / 5 to 10k | 2k main set, 4k only for a proven close view | 3 to 6 |
| Standard character or enemy | 20 to 35k | 8 to 15k / 2 to 5k | shared 1 to 2k | 1 to 3 |
| Large creature or boss | 120 to 200k if the target allows | 40k / 12k | 2 to 4k | 4 to 8 |
| Player vehicle | 60 to 120k | 20 to 40k / 5 to 10k | 2k body, shared parts | 3 to 6 |
| Traffic or prop vehicle | 10 to 25k | 4k / 1k | shared atlas | 1 to 2 |
| Architecture module | 0.5 to 5k per piece | silhouette variants | tiles 1 to 2k plus trim sheet | 1 to 2 |
| Hero building | 20 to 80k | 8k / 2k | tiles, trims, unique decals | 3 to 6 |
| Small prop | 0.3 to 3k | 0.1 to 1k | shared atlas 1 to 2k | 1 |
| Hero weapon | 10 to 30k | 3k / 1k | 2k unique | 1 to 2 |
| Environment piece | 2 to 20k | 0.5 to 5k / 0.2 to 1k | tileable plus detail normal | 1 |

Runtime counts differ from the modelling viewport because UV and normal splits duplicate
vertices; record the engine's measured counts, not Blender's.

LOD transitions are tuned by screen size. Preserve the head, shoulder and weapon silhouette,
garment thickness and joint deformation; remove tiny ornaments and merge material groups before
sacrificing a limb's outline. Decide how skeletal LOD reduces finger, cloth, wing-tip and facial
work. Validate transitions during motion; a static distance sweep misses snapping garments and
changing weapon grips. Colliders and shadow proxies are independent from sculpt detail.

Profile the worst realistic scene (the crowd cap, four players, worst-case materials, cloth and
effects), not one idle asset in a hallway. Reduce the largest measured cost first; keep readable
telegraphs and responsive controls ahead of decorative detail.

## 4. Review scene and acceptance checklist

`review_render.py` can render neutral clay, material, wireframe and UV checker views with
camera controls for matching a reference. It can include a scale ruler (`--show-ref`) and
target a displayed height in pixels. Read the actual silhouette height for a size-sensitive
review. Choose views and lighting for the issue being tested, including the in-game scene if
lighting or crowd density affects readability.

Select checks against the brief and the files being delivered. Use comparable poses, cameras and framing.

- Compare silhouette, proportions and part breakdown in the views supported by the references.
  Give measurements for the remaining comparable deviations and preview the intended viewing conditions.
- Role or type is recognisable at gameplay size, in motion and in greyscale; important outlines
  survive shadow and fog.
- Anatomy, costume or panel assembly and articulation make physical sense; contact points sit on
  the ground; hands hold weapons; wheels touch the floor.
- Normal, roughness and metallic response stay stable under changing light; no baked lighting
  fights the scene.
- Joints, hinges, wings, doors and wheels move through their full range cleanly; no holes between
  modular pieces; no interpenetration on the extreme-pose sheet.
- Secondary motion has no visible body or weapon penetration in ordinary play, a controlled
  fallback, and survives teleports and low frame rates.
- Test the playback mode and agreed events for the delivered clips, including the loop seam for
  looping clips. Check applicable impact, projectile origin and telegraph behaviour in gameplay.
- Check role and timing for the LODs being delivered. Review validator findings for the selected
  geometry and confirm required dependencies and appearance in the round trip.
- Record the surfaces and dimensions inferred from incomplete references.

## 5. Delivery and receiver checks

Keep the editable source the recipient needs, such as a parameterized module, a DCC scene or
a dimensioned CAD model. When a file is requested, choose a format supported by the receiver.
Export the required model hierarchy, attachments, materials and clips. Open the saved file
in a clean instance of the target loader. Check world bounds, contact surfaces, attachment
frames, dependencies and poses according to the brief. If the receiving application is
unavailable, identify the loader used for the check and the observations still needed there.

### Blender master and export tools

For a Blender-authored asset, keep the .blend when the project needs an editable master.
Select the required meshes, deformation bones, sockets, colliders and clips. Leave production
helpers outside the delivery selection unless the receiver needs them.

Blender's glTF exporter carries meshes, skins, morph targets and animation of object transforms,
pose bones and shape keys, with Action or NLA export modes. Physics, procedural shading and
control rigs do not become engine behaviour; bake materials first (bake_maps.py) and treat
cloth and rig logic as separate runtime work (glTF export reference:
https://docs.blender.org/manual/en/latest/addons/import_export/scene_gltf2.html).

The optional roundtrip.py check opens the saved export in a blank Blender scene.
Compare the resulting report with the brief and manifest, including bounds, triangle counts, mesh and
material names, image availability, and any required bones or clips. The bundled roundtrip.py checks
for missing meshes and images, geometry below the ground plane, a supplied target height, and render
errors. Review the recorded fields for other requirements. The bundled scripts use metre-based world
coordinates for their bounds. For other unit conventions, check conversion against a known dimension.

For a runtime budget, measure vertex and material counts in the target engine under the
project's import settings.

Manifest (asset-manifest.json, written by export_delivery.py): units and axes for authoring and
export, target height, bounds, files per LOD with tri counts, materials, textures with colour
spaces, texture contract and packing, skeleton with deform bone names and roots, sockets with
world transforms and axis convention, colliders, animation contract pointer, inferred parts, and
external dependencies. Review these values against the actual export. Check requested clip names
on import even if the manifest lists source Actions. Record additional engine settings when they are
required to reproduce the intended result.

Animation contract (animation-contract.json): per clip name, fps, frame range, length in seconds,
loop flag, events in seconds from pose markers, and any speed, blend direction, root motion or
interruption properties set on the Action.
