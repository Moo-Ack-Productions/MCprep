import json
import re
from enum import Enum
from pathlib import Path
from typing import Dict, List, Tuple

from mathutils import Vector

# =============================================================================
# SCENE CONSTANTS
# =============================================================================

# The collection where appended source assets stay hidden from the active view
EXCLUDE_COL_NAME = "MCprep_MeshSwap_Assets"


# Regex to remove the '.001, .002, ...' suffixes from material names and asset names
RE_DOT_EXTENSION = re.compile(r'\.\d+$')

# =============================================================================
# MATERIAL NAME NORMALIZATION & DIRECTIONALITY
# =============================================================================

# Suffixes to be stripped from the raw names to get the normalized name.
# Targets: Raw Material Names (mat_raw) -> Used to generate Base Material Names (mat_base)
ASSET_PREFIXES = (
	"minecraft_block-",
	"minecraft_entity-",
	"jmc2obj_block-",
	"mwo_",
)

# Suffixes to be stripped from the base material names to get the normalized block ID.
# Targets: Base Material Names (mat_base) -> Used to generate Face Block IDs (mat_block_id)
SUFFIXES_TO_REMOVE = (
	'_side', '_front', '_top', '_bottom', '_back', '_up', '_down',
	'_north', '_south', '_west', '_east', '_inside', '_outside',
	'_left', '_right'
	)


# Suffixes to identify the directional capabilities based on the material names.
# Targets: Base Material Names (mat_base)
SUFFIXES_TOP = ('_top', '_up')
SUFFIXES_BOTTOM = ('_bottom', '_down')
SUFFIXES_FRONT = ('_front', '_north')
SUFFIXES_BACK = ('_back', '_south')
SUFFIXES_SIDE = ('_side', '_west', '_east')


class MaterialDirection(Enum):
	"""
	Directional material categories binding face's material name suffixes to `AssetProperties` fields.

	Members:
		- `FRONT` | `BACK` | `TOP` | `BOTTOM` | `SIDE`

	Attributes:
		value (str): Direction identifier (`'front'`, `'back'`, `'top'`, `'bottom'`, `'side'`).
		capability_prop (str): `AssetProperties` boolean flag name (e.g. `'imp_has_front'`).
		override_prop (str): `AssetProperties` material override slot name (e.g. `'mat_front'`).
		suffixes (Tuple[str, ...]): Base material suffixes mapped to this direction.
	"""

	capability_prop: str
	override_prop: str
	suffixes: Tuple[str, ...]

	FRONT  = ("front",  "imp_has_front",  "mat_front",  SUFFIXES_FRONT)
	BACK   = ("back",   "imp_has_back",   "mat_back",   SUFFIXES_BACK)
	TOP    = ("top",    "imp_has_top",    "mat_top",    SUFFIXES_TOP)
	BOTTOM = ("bottom", "imp_has_bottom", "mat_bottom", SUFFIXES_BOTTOM)
	SIDE   = ("side",   "imp_has_side",   "mat_side",   SUFFIXES_SIDE)

	def __new__(cls, value: str, capability_prop: str, override_prop: str, suffixes: Tuple[str, ...]):
		obj = object.__new__(cls)
		obj._value_ = value
		obj.capability_prop = capability_prop
		obj.override_prop = override_prop
		obj.suffixes = suffixes
		return obj


# =============================================================================
# BLOCK HANDLER CLASSIFICATION REGISTRIES
# =============================================================================

class SpecialBlockType(Enum):
	"""Defines the handling behavior of the face/block."""

	STANDARD = "standard"
	DOOR = "door"
	TRAPDOOR = "trapdoor"
	ROD_LIKE = "rod_like"
	BILLBOARD = "billboard"
	ONE_FACE_UP = "one_face_up"
	ONE_FACE_FORWARD = "one_face_forward"
	CHEST = "chest"
	NO_CHANGE = "no_change"


# Targets: Face Block IDs (mat_block_id)
FORCED_STANDARD_BLOCKS = (
	'sea_lantern', 'jack_o_lantern'
)


# Targets: Face Block IDs (mat_block_id)
IS_BILLBOARD = (
		'acacia_sapling', 'allium', 'amethyst_cluster', 'azure_bluet', 'bamboo_sapling',
		'big_dripleaf_stem', 'birch_sapling', 'blue_orchid', 'brain_coral', 'brown_mushroom',
		'bubble_coral', 'bush', 'cactus_flower', 'cave_vines', 'cherry_sapling',
		'closed_eyeblossom', 'cobweb', 'copper_chain', 'cornflower', 'crimson_fungus',
		'crimson_roots', 'dandelion', 'dark_oak_sapling', 'dead_brain_coral', 'dead_bubble_coral',
		'dead_bush', 'dead_fire_coral', 'dead_horn_coral', 'dead_tube_coral', 'exposed_copper_chain',
		'fern', 'fire_coral', 'firefly_bush', 'golden_dandelion', 'hanging_roots',
		'horn_coral', 'iron_chain', 'jungle_sapling', 'kelp', 'large_amethyst_bud',
		'large_fern', 'lilac', 'lily_of_the_valley', 'mangrove_propagule', 'medium_amethyst_bud',
		'melon_stem_stage', 'nether_sprouts', 'oak_sapling', 'open_eyeblossom', 'orange_tulip',
		'oxeye_daisy', 'oxidized_copper_chain', 'pale_hanging_moss', 'pale_oak_sapling', 'peony',
		'pink_tulip', 'pointed_dripstone', 'poplar_sapling', 'poppy', 'pumpkin_stem_stage',
		'red_mushroom', 'red_shrub', 'red_tulip', 'rose_bush', 'short_dry_grass',
		'short_grass', 'small_amethyst_bud', 'small_dripleaf', 'spruce_sapling', 'sugar_cane',
		'sulfur_spike', 'sunflower', 'sweet_berry_bush_stage', 'tall_dry_grass', 'tall_grass',
		'torchflower', 'tube_coral', 'twisting_vines', 'warped_fungus', 'warped_roots',
		'weathered_copper_chain', 'weeping_vines', 'white_tulip', 'wither_rose',
		'campfire_fire', 'soul_campfire_fire'
)


# Targets: Face Block IDs (mat_block_id)
IS_ROD_LIKE = (
	'end_rod', 'soul_torch', 'torch', 'redstone_torch', 'redstone_torch_off',
	'lightning_rod', 'lightning_rod_on', 'lever', 'brewing_stand'
)


# Targets: Face Block IDs (mat_block_id)
ONE_FACE_UP = (
		'activator_rail', 'detector_rail', 'frogspawn', 'glow_lichen', 'leaf_litter',
		'lily_pad', 'pale_moss_carpet_side_small', 'pale_moss_carpet_side_tall', 'powered_rail', 'rail',
		'redstone_dust', 'resin_clump', 'sculk_vein', 'tripwire', 'spore_blossom_base'
)


# Targets: Face Block IDs (mat_block_id)
ONE_FACE_FORWARD = (
		'ladder', 'vine', 'stonecutter_saw'
)


# Targets: Face Block IDs (mat_block_id)
NO_CHANGE = (
	'fire_0', 'soul_fire', 'lantern', 'beetroots_stage', 'carrots_stage',
	'nether_wart_stage', 'potatoes_stage', 'sweet_berry_bush_stage', 'wheat_stage', 'scaffolding'
)


# =============================================================================
# BLOCK DIRECTIONALITY & CULLING
# =============================================================================

# --- Directionality ---

# Targets: Object Names (Normalized to `mat_block_id` via `clean_name)
IS_DIRECTIONAL = frozenset((
	'chest', 'grindstone', *IS_BILLBOARD, *IS_ROD_LIKE, *ONE_FACE_UP, *ONE_FACE_FORWARD
))


# --- Culling ---

# Identifies if a block is two blocks high, requiring top-half culling to prevent duplicates. (If not/cant be culled defined from imported asset property)
# Targets: Candidate Block Names (winner_name), which are derived from Face Block IDs (mat_block_id) and Base Material Names (mat_base)
DOUBLE_BLOCKS = (
	"lilac", "rose_bush", "peony", "large_fern", "tall_seagrass",
	"pitcher_crop", "sunflower"
)


# Identifies and removes the top-half faces for double-block culling.
# Targets: Base Material Names (mat_base)
DOUBLE_BLOCK_TOP_KEYWORDS = ('_top', '_upper')


# Delete faces using these specific materials; do not process or swap them.
# Targets: Face Block IDs (mat_block_id)
SKIPPED_BLOCK_IDS = (
	"stonecutter",
	"azalea_plant",
	"spore_blossom",
	"sculk_sensor_tendril_active",
	"sculk_sensor_tendril_inactive",
	"calibrated_sculk_sensor_amethyst",
)


# Delete faces using these specific materials; do not process or swap them.
# Targets: Base Material Names (mat_base)
SKIPPED_MAT_BASES = (
	"sunflower_back", "sunflower_front"
)


# =============================================================================
# SCORING & FINGERPRINTING
# =============================================================================

# --- Candidate Scoring Constants ---

class ScoreBounty:
	"""Point values for candidate block resolution scoring."""

	AUTO_WIN_OBJECT = 1000
	AUTO_WIN_KEYWORD = 500
	STATE_MATCH = 100
	EXACT_MATCH = 50
	PARTIAL_MATCH = 10
	MATCH_COUNT_MULTIPLIER = 20
	MATERIAL_BLACKLIST_PENALTY = 200
	BLOCK_BLACKLIST_PENALTY = 200


# Keywords to find the best match when multiple blocks share materials.
# Targets: Face Block IDs (mat_block_id) and Base Material Names (mat_base)
CANDIDATE_STATE_KEYWORDS = (
	'on', 'lit', 'off', 'powered', 'active', 'inactive', 'open', 'closed',
	'empty', 'occupied', 'awake', 'dormant', 'ejecting', 'crafting',
	'triggered', 'stage0', 'stage1', 'stage2', 'checkered', 'sticky'
)


# Decreases the score for generic materials that can cause a false positive match.
# Targets: Base Material Names (mat_base)
MATERIAL_PENALTY_BLACKLIST = ('dirt', 'stone')


# Decreases the score for more special blocks that reuse other block materials that can cause a false positive match.
# Targets: Face Block IDs (mat_block_id)
CANDIDATE_BLOCK_PENALTY_BLACKLIST = ('furnace',)


# Auto-Win scoring bypasses for specific keyword identifiers.
# Targets: Face Block IDs (mat_block_id) and Base Material Names (mat_base)
AUTO_WIN_KEYWORDS = ('bookshelf', 'farmland', 'farmland_moist')


# Auto-Win scoring bypasses for explicit exact asset matches.
# Targets: Face Block IDs (mat_block_id) and Base Material Names (mat_base)
AUTO_WIN_OBJECT = ('crafter_crafting', 'carved_pumpkin', 'jack_o_lantern')


# --- Fingerprint Registry ---

def load_fingerprints() -> Dict[str, Dict[str, Dict[str, List[float]]]]:
	"""Load geometry fingerprint registry, discard JSON-only `_comment` entries."""
	fingerprint_path = (
		Path(__file__).resolve().parent / ".." / ".." / "MCprep_resources" / "meshswap_fingerprints.json"
	).resolve()

	if not fingerprint_path.is_file():
		raise FileNotFoundError(
			"MCprep Initialization Error: Cannot find the required fingerprint file at:"
			f"\n'{fingerprint_path}'\n"
		)

	try:
		with open(fingerprint_path, encoding="utf-8") as file:
			return json.load(
				file,
				object_hook=lambda dic: {
					key: val
					for key, val in dic.items()
					if key != "_comment"
				}
			)
	except PermissionError as e:
		raise PermissionError(
			"MCprep Initialization Error: Permission denied when trying to read fingerprint file at:"
			f"\n'{fingerprint_path}'.\n"
			"Please check file read permissions or try running Blender with appropriate access rights."
		) from e
	except json.JSONDecodeError as e:
		raise ValueError(
			"MCprep Initialization Error: Failed to parse fingerprint JSON file at:"
			f"\n'{fingerprint_path}'\n"
			f"Check JSON syntax near line {e.lineno}, column {e.colno}: {e.msg}"
		) from e


# The Fingerprint JSON keys map to Library Asset Names (winner_name) and Base Material Names (mat_base)
FINGERPRINT_REGISTRY = load_fingerprints()


# =============================================================================
# EXPORTER PLACEMENT FIXES
# =============================================================================

class MatchType(Enum):
	"""Defines how asset names should be matched for exporter placement offsets fix."""
	PARTIAL = "PARTIAL"
	EXACT = "EXACT"

# Custom spatial offsets to realign exporter-specific block models.
#
# Match Types:
# - PARTIAL: Substring matching | Key found anywhere in asset name `(key in asset_name)`.
#				Applies a single offset to all variants (e.g., "torch", "soul_torch").
# - EXACT:   Strict matching | Key must exactly match the asset name `(key == asset_name)`.
#
# NOTE: First matching entry wins; order determines priority. Place broad PARTIAL matches carefully.
#		Normally, place PARTIAL matches before EXACT matches.

# Targets: Library Asset Names (importName)
JMC2OBJ_OFFSETS: Dict[str, Tuple[MatchType, Tuple[float, float, float]]] = {
	"torch":           (MatchType.PARTIAL, (0.0, 0.0, 0.03125)),
	"lantern_hanging": (MatchType.PARTIAL, (0.0, 0.0, 0.024143)),
	"dragon_egg":      (MatchType.EXACT,   (0.0, 0.0, 0.1247)),
	"hopper":          (MatchType.EXACT,   (0.0, 0.0, 0.906)),
	"stonecutter_saw": (MatchType.EXACT,   (0.0, 0.0, -0.0315))
}


# =============================================================================
# INSTANCING CONSTANTS
# =============================================================================

PROXY_FACE_SIZE = 0.05


PROXY_QUAD_VERTS = (
	Vector((-PROXY_FACE_SIZE, -PROXY_FACE_SIZE, 0)),
	Vector((PROXY_FACE_SIZE, -PROXY_FACE_SIZE, 0)),
	Vector((PROXY_FACE_SIZE, PROXY_FACE_SIZE, 0)),
	Vector((-PROXY_FACE_SIZE, PROXY_FACE_SIZE, 0))
)


# =============================================================================
# SPATIAL OVERRIDES
# =============================================================================

# These are the specific snap grid size and the merge boundaries for smaller, complex, or larger blocks.

DEFAULT_SPATIAL_VALUES = (0.125, 0.5)  # (GRID_SIZE, MERGE_THRESHOLD)

# Format: "mat_block_id": (grid_value, threshold_value)
# Targets: Face Block IDs (mat_block_id)
BLOCK_SPATIAL_OVERRIDES = {
	"sea_pickle": (0.0625, 0.15),
	"campfire_fire": (0.5, 1.0),
	"soul_campfire_fire": (0.0625, 1.0),
	"campfire_log": (0.0625, 1.0),
	"campfire_log_lit": (0.0625, 1.0),
	"grindstone_side": (0.125, 1.0),
	"grindstone_pivot": (0.125, 1.0),
	"grindstone_round": (0.125, 1.0),
	"bell": (0.0625, 2.0),
	"anvil": (0.0625, 2.0),
	"hopper": (0.0625, 1.0),
	"fire_0": (0.5, 1.0),
	"soul_fire": (0.5, 1.0),
	"dragon_egg": (0.0625, 1.0),
	"scaffolding": (0.125, 1.0),
	"beetroots_stage0": (0.125, 1.0),
	"beetroots_stage1": (0.125, 1.0),
	"beetroots_stage2": (0.125, 1.0),
	"beetroots_stage3": (0.125, 1.0),
	"carrots_stage0": (0.125, 1.0),
	"carrots_stage1": (0.125, 1.0),
	"carrots_stage2": (0.125, 1.0),
	"carrots_stage3": (0.125, 1.0),
	"nether_wart_stage0": (0.125, 1.0),
	"nether_wart_stage1": (0.125, 1.0),
	"nether_wart_stage2": (0.125, 1.0),
	"potatoes_stage0": (0.125, 1.0),
	"potatoes_stage1": (0.125, 1.0),
	"potatoes_stage2": (0.125, 1.0),
	"potatoes_stage3": (0.125, 1.0),
	"sweet_berry_bush_stage0": (0.125, 1.0),
	"sweet_berry_bush_stage1": (0.125, 1.0),
	"sweet_berry_bush_stage2": (0.125, 1.0),
	"sweet_berry_bush_stage3": (0.125, 1.0),
	"wheat_stage0": (0.125, 1.0),
	"wheat_stage1": (0.125, 1.0),
	"wheat_stage2": (0.125, 1.0),
	"wheat_stage3": (0.125, 1.0),
	"wheat_stage4": (0.125, 1.0),
	"wheat_stage5": (0.125, 1.0),
	"wheat_stage6": (0.125, 1.0),
	"wheat_stage7": (0.125, 1.0),
	"lectern": (0.5, 0.95),
	"sculk_sensor": (0.125, 0.65),
	"calibrated_sculk_sensor": (0.125, 0.65),
	"calibrated_sculk_sensor_input": (0.125, 0.65),
}
