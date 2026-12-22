from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from . import meshswap_config as cfg
from .asset_io import checkExternal
from .blender_utils import normalize_material_names
from .debug import debug_log, print_debug_json
from .meshswap_config import ScoreBounty
from .models import (
	AssetProperties,
	GridBlockGroup,
	SwapSession,
)

# =============================================================================
# DATACLASSES
# =============================================================================

# --- Candidate matching ---
@dataclass
class MaterialStats:
	"""Used in candidate resolution to track material frequency and surface area."""
	count: int = 0
	area: float = 0.0


@dataclass
class CandidateMatch:
	"""Caches the winning asset context that match a specific material fingerprint."""
	winner_name: str
	props: Optional[AssetProperties]
	material_overrides: Dict[str, cfg.MaterialDirection] = field(default_factory=dict)


# =============================================================================
# FINGERPRINTING & CANDIDATE SCORING
# =============================================================================

def _check_fingerprint_match(
	material_fingerprint: Dict[str, MaterialStats], session: SwapSession, debug_level: int
) -> Tuple[Optional[str], Optional[AssetProperties]]:
	"""Returns the first asset whose material fingerprint matches the registry."""
	for block_name, exporter_fingerprints in cfg.FINGERPRINT_REGISTRY.items():
		for exporter_name, criteria in exporter_fingerprints.items():
			is_match = True

			for mat_name, (target_count, target_area) in criteria.items():
				actual_stats = material_fingerprint.get(mat_name)

				# Counts must match exactly; areas has a small floating-point error tolerance
				# when comparing fingerprint values.
				if (
					not actual_stats
					or actual_stats.count != target_count
					or abs(actual_stats.area - target_area) > 0.001
				):
					is_match = False
					break

			if is_match:
				candidate_props = checkExternal(session, block_name)
				if candidate_props:
					debug_log(debug_level,
						f"    Fingerprint Match: Identified as '{block_name}' (via {exporter_name})\nFingerprint: {material_fingerprint}\nCriteria: {criteria}",
					)
					return block_name, candidate_props

	return None, None


def _get_best_scored_candidate(
	placement: GridBlockGroup, material_names: Tuple[str, ...], session: SwapSession, debug_level: int
) -> Tuple[Optional[str], Optional[AssetProperties]]:
	"""Scores potential candidates and returns the asset with the highest matching score"""
	valid_faces = [face for face in placement.faces if not face.is_ignored]
	faces_to_use = valid_faces if valid_faces else placement.faces

	detected_states = {
		kw
		for kw in cfg.CANDIDATE_STATE_KEYWORDS
		if any(f"_{kw}" in mat_name or mat_name.endswith(kw) for mat_name in material_names)
	}

	base_ids = {face.material.mat_block_id for face in faces_to_use}
	candidate_names = (
		base_ids
		| {face.material.mat_base for face in faces_to_use}
		| {
			f"{base_id}_{state}"
			for base_id in base_ids
			for state in detected_states
			if not base_id.endswith(f"_{state}")
		}
	)

	debug_log(debug_level, f"    Checking if Candidates exist: {candidate_names}")
	best_candidate, best_score, best_assets_props = None, float("-inf"), None

	for cand_name in candidate_names:
		candidate_props = checkExternal(session, cand_name)
		if not candidate_props:
			continue

		cand_score = score_candidate(cand_name, material_names, debug_level)
		if cand_score > best_score:
			best_candidate = cand_name
			best_score = cand_score
			best_assets_props = candidate_props

	if best_candidate:
		debug_log(debug_level, f"    Result: WINNER '{best_candidate}' via scoring.")

	return best_candidate, best_assets_props


def score_candidate(block_name: str, materials: Tuple[str, ...], debug_level: int) -> int:
	"""
	Calculates a match score for a candidate asset against the provided group of materials.

	Args:
		block_name: The block name of the candidate asset being scored.
		materials: A tuple of material base names present on the scanned geometry group.
		debug_level: Integer flag to control debug printing.
	"""
	score = 0
	detected_state = None

	debug_log(debug_level, f"	Scoring Candidate: '{block_name}'")

	# 1. State Detection (e.g., 'on', 'open', 'lit')
	for state_keyword in cfg.CANDIDATE_STATE_KEYWORDS:
		if f"_{state_keyword}" in block_name or block_name.endswith(state_keyword):
			detected_state = state_keyword
			break

	# 2. Auto-Win Check
	if block_name in cfg.AUTO_WIN_OBJECT:
		debug_log(debug_level, f"		+{ScoreBounty.AUTO_WIN_OBJECT}: Auto-win OBJECT match '{block_name}'")
		return ScoreBounty.AUTO_WIN_OBJECT
	elif not detected_state and block_name in cfg.AUTO_WIN_KEYWORDS:
		debug_log(debug_level, f"		+{ScoreBounty.AUTO_WIN_KEYWORD}: Auto-win KEYWORD match '{block_name}'")
		return ScoreBounty.AUTO_WIN_KEYWORD

	# 3. Blacklist block Penalty
	if block_name in cfg.CANDIDATE_BLOCK_PENALTY_BLACKLIST:
		debug_log(
			debug_level,
			f"		-{ScoreBounty.BLOCK_BLACKLIST_PENALTY}: Blacklist block penalty for '{block_name}'",
		)
		score -= ScoreBounty.BLOCK_BLACKLIST_PENALTY

	# 4. Material Matching Loop
	match_count = 0
	state_suffix = f"_{detected_state}" if detected_state else None
	for material_name in materials:
		# Blacklist material Penalty
		if material_name in cfg.MATERIAL_PENALTY_BLACKLIST:
			score -= ScoreBounty.MATERIAL_BLACKLIST_PENALTY
			debug_log(
				debug_level,
				f"		-{ScoreBounty.MATERIAL_BLACKLIST_PENALTY}: Blacklist material penalty for '{material_name}'",
			)
			continue

		# State Match (Bonus if state (ex. 'lit') material matches state block)
		if state_suffix and (state_suffix in material_name or material_name.endswith(detected_state)):
			score += ScoreBounty.STATE_MATCH
			debug_log(
				debug_level,
				f"		+{ScoreBounty.STATE_MATCH}: State keyword '{detected_state}' matches in material '{material_name}'",
			)

		# Exact Match
		if material_name == block_name:
			score += ScoreBounty.EXACT_MATCH
			match_count += 1
			debug_log(debug_level, f"		+{ScoreBounty.EXACT_MATCH}: Exact match '{material_name}'")
			continue

		# Partial Match
		elif block_name in material_name:
			score += ScoreBounty.PARTIAL_MATCH
			match_count += 1
			debug_log(
				debug_level, f"		+{ScoreBounty.PARTIAL_MATCH}: Partial match '{block_name}' in '{material_name}'"
			)

	# 5. Tie-breakers
	score += len(block_name)  # Favor specific names over short ones
	score += match_count * ScoreBounty.MATCH_COUNT_MULTIPLIER  # Favor candidates matching more materials

	debug_log(debug_level, f"		+{len(block_name)}: Length of block name '{block_name}'")
	debug_log(
		debug_level,
		f"		+{match_count * ScoreBounty.MATCH_COUNT_MULTIPLIER}: Match count bonus for {match_count} matches",
	)
	debug_log(debug_level, f"	TOTAL SCORE: '{score}' for block {block_name}")

	return score


def resolve_candidates(
	session: SwapSession, placements: List[GridBlockGroup]
) -> Tuple[Dict[str, List[GridBlockGroup]], Set[int]]:
	"""
	Determine each block placement's most appropriate replacement asset, that is
	available in the external library.

	A structural/material fingerprint is cached so repeated block shapes avoid
	repeating fingerprint lookup, candidate scoring, and material direction override analysis.

	Returns:
		A tuple containing:
			- A dictionary mapping the block asset name to the list of where that block will be placed (GridBlockGroup)
			- A set of polygon indices marked for deletion.
	"""
	debug_level = -41

	resolved_placements: Dict[str, List[GridBlockGroup]] = defaultdict(list)
	faces_to_delete = set()
	candidate_cache: Dict[Tuple, Optional[CandidateMatch]] = {}

	for placement in placements:
		material_fingerprint: Dict[str, MaterialStats] = defaultdict(MaterialStats)
		for face in placement.faces:
			stats = material_fingerprint.setdefault(face.material.mat_base, MaterialStats())
			stats.count += 1
			stats.area += face.poly_area or 0.0

		material_names = tuple(sorted(material_fingerprint.keys()))

		# Rounded to four decimal places to handle floating-point
		# area differences.
		finger_hash = tuple(
			sorted((mat_name, stats.count, round(stats.area, 4)) for mat_name, stats in material_fingerprint.items())
		)

		cache_key = (material_names, finger_hash)

		if cache_key in candidate_cache:
			match_data = candidate_cache[cache_key]
			if match_data is None:
				continue
			debug_log(debug_level, "    Cache Hit: Reusing structural/scoring result")
		else:
			debug_log(-42, "    Material Fingerprint:")
			print_debug_json(material_fingerprint, -42)
			winner_name, winner_props = _check_fingerprint_match(material_fingerprint, session, debug_level)

			if not winner_name:
				debug_log(debug_level, "    Fingerprint: No match. Running fallback scoring...")
				winner_name, winner_props = _get_best_scored_candidate(placement, material_names, session, debug_level)

			if not winner_name:
				candidate_cache[cache_key] = None
				continue

			# Pre-calculate material direction overrides once per candidate
			material_overrides: Dict[str, cfg.MaterialDirection] = {}
			if winner_props:
				for direction in cfg.MaterialDirection:
					target_material = getattr(winner_props, direction.override_prop, None)
					if target_material:
						_, target_mat_base, _ = normalize_material_names(target_material.name)
						material_overrides[target_mat_base] = direction

			match_data = CandidateMatch(winner_name, winner_props, material_overrides)
			candidate_cache[cache_key] = match_data

		# Apply custom directional type overrides from the replacement asset
		if match_data.material_overrides:
			for face in placement.faces:
				if not face.is_ignored and face.material.mat_base in match_data.material_overrides:
					override_direction = match_data.material_overrides[face.material.mat_base]
					face.material.direction_type = override_direction

		# Add all faces (ignored and valid) to deletion list since a valid replacement was found
		faces_to_delete.update(face.poly_index for face in placement.faces)

		# Strip ignored faces before appending to the final returned mapping
		placement.faces = [face for face in placement.faces if not face.is_ignored]

		if placement.faces:
			resolved_placements[match_data.winner_name.lower()].append(placement)

	return resolved_placements, faces_to_delete


# =============================================================================
# BLOCK-GROUP POST-PROCESSING FILTERS
# =============================================================================

def handle_special_blocks(placements: List[GridBlockGroup]) -> List[GridBlockGroup]:
	"""
	Checks each GridBlockGroup for specific multi-material logic.
	Filters duplicate items like logs existing alongside fire patches to avoid duplicate block spawns.
	"""
	fire_materials = frozenset(("campfire_fire", "soul_campfire_fire"))

	for placement in placements:
		# CAMPFIRE Logic:
		# If a campfire has both logs and fire, flag log faces for removal
		# so only the fire faces remain.
		has_log = any("campfire_log" in f.material.mat_block_id for f in placement.faces)
		has_fire = any(f.material.mat_block_id in fire_materials for f in placement.faces)

		if has_log and has_fire:
			for f in placement.faces:
				if "campfire_log" in f.material.mat_block_id:
					f.is_ignored = True

	return placements


def filter_double_blocks(resolved_placements: Dict[str, List[GridBlockGroup]], faces_to_delete: Set[int]) -> None:
	"""Removes the top half of double-height blocks to prevent duplicate spawns."""
	for block_name in tuple(resolved_placements.keys()):
		if not (block_name in cfg.DOUBLE_BLOCKS or block_name.endswith("_door")):
			continue

		is_pitcher_crop = "pitcher_crop" in block_name
		valid_placements = []

		for placement in resolved_placements[block_name]:
			faces_to_delete.update(
				face.poly_index
				for face in placement.faces
				if not is_pitcher_crop and any(kw in face.material.mat_base for kw in cfg.DOUBLE_BLOCK_TOP_KEYWORDS)
			)

			placement.faces = [
				face
				for face in placement.faces
				if (
					is_pitcher_crop and "_stage_4" not in face.material.mat_base
				)  # pitcher crop special rule (Only stage 4 is double)
				or (
					not is_pitcher_crop
					and not any(kw in face.material.mat_base for kw in cfg.DOUBLE_BLOCK_TOP_KEYWORDS)
				)
			]

			if placement.faces:
				valid_placements.append(placement)

		if valid_placements:
			resolved_placements[block_name] = valid_placements
		else:
			del resolved_placements[block_name]


def apply_custom_culling(
	resolved_placements: Dict[str, List[GridBlockGroup]],
	faces_to_delete: Set[int],
	session: SwapSession,
	block_asset_cache: Dict[str, AssetProperties],
) -> None:
	"""Removes specific faces from placements based on the asset's custom 'cull_materials' property."""
	for block_name, placements in tuple(resolved_placements.items()):
		# Pre-cache the asset properties here to grab the culling data
		if block_name not in block_asset_cache:
			result = checkExternal(session, block_name)
			if result:
				block_asset_cache[block_name] = result

		asset_props = block_asset_cache.get(block_name)
		if not asset_props or not asset_props.cull_materials:
			continue

		valid_placements = []
		for placement in placements:
			kept_faces = []
			for face in placement.faces:
				# Compare against the original material base
				if face.material.mat_base in asset_props.cull_materials:
					faces_to_delete.add(face.poly_index)
				else:
					kept_faces.append(face)

			placement.faces = kept_faces
			if placement.faces:
				valid_placements.append(placement)

		if valid_placements:
			resolved_placements[block_name] = valid_placements
		else:
			del resolved_placements[block_name]
