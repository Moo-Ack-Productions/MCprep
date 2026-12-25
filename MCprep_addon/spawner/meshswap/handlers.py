import math
from typing import Optional

from mathutils import Euler, Matrix, Vector

from . import meshswap_config as cfg
from .math_utils import (
	build_orthonormal_basis,
	get_uv_extents,
)
from .meshswap_config import MaterialDirection, SpecialBlockType
from .models import FaceGeometry, HandlerResult, ScanData

# =============================================================================
# STATIC MATH and Constants
# =============================================================================

ROT_45_Z = Matrix.Rotation(math.pi / 4, 3, "Z")
# Lever source geometry is exported with a fixed X-axis orientation offset
LEVER_ROT_MATRIX = Matrix.Rotation(math.radians(38.8052), 3, "X")

_CHEST_IGNORED_KEYWORDS = ("chest_top", "chest_side", "chest_latch", "chest_back")


# =============================================================================
# HANDLER MATH & POSITION HELPERS
# =============================================================================

def calculate_face_rotation(data: ScanData, is_top: bool = False, is_front: bool = False) -> Optional[Euler]:
	"""
	Calculates a block's World Space rotation based on a single directional face.

	Args:
		data: Scan payload containing geometry normals and UV vector data.
		is_top: If True, calculates rotation treating the face as a top-oriented surface.
		is_front: If True, calculates rotation treating the face as a front-oriented surface.

	Returns:
		Rotation representing the block's world orientation, or None if invalid.
	"""
	grid_rot = data.mapper.grid_to_world
	_, uv_bitangent = data.uv_vectors

	if is_top:
		up = data.geometry.world_normal
		forward = -uv_bitangent if uv_bitangent else (grid_rot @ Vector((0, -1, 0)))
	elif is_front:
		forward = data.geometry.world_normal
		up = uv_bitangent if uv_bitangent else Vector((0, 0, 1))
	else:
		return None

	x_axis, y_axis, z_axis = build_orthonormal_basis(forward, up, grid_rot)
	return Matrix((x_axis, y_axis, z_axis)).transposed().to_euler()


def nudged_grid_pos(geometry: FaceGeometry, nudge_dist: float, use_world_space: bool = False) -> Vector:
	"""Offsets a sample point inward (opposite of normal), to avoid floating-point edge snapping issues."""
	normal = geometry.world_normal if use_world_space else geometry.grid_normal
	pos = geometry.world_pos if use_world_space else geometry.grid_pos

	return pos - (normal * nudge_dist)


# =============================================================================
# SPECIAL GEOMETRY & BLOCK HANDLERS
# =============================================================================

# Each handler maps a scanned face to its block placement center (and, when
# needed, a custom rotation or directional override):
# - Grid-aligned handlers (Standard, Door, Trapdoor) return a Grid Space
#   position and `nudge_offset` toward the block center for clustering.
# - Decoupled handlers (Rod, Chest, Billboard, etc.) bypass grid snapping
#   and compute exact World Space positions/rotations directly (e.g. offsetting
#   thin faces inward or canceling a billboard's 45-degree cross rotation).

def handle_standard(data: ScanData) -> Optional[HandlerResult]:
	"""Calculate placement for standard block from its face bounds (e.g. Grass, Dirt, Stone)."""
	verts_grid = [
		data.mapper.local_to_grid_pos(data.mesh_vertices[v_idx].co)
		for v_idx in data.poly.vertices
	]

	xs, ys, zs = zip(*verts_grid)
	min_bounds = Vector((min(xs), min(ys), min(zs)))
	max_bounds = Vector((max(xs), max(ys), max(zs)))

	nudge_dist = (max_bounds - min_bounds).length * 0.35354
	grid_size = (
		cfg.BLOCK_SPATIAL_OVERRIDES.get(
			data.material.mat_block_id, cfg.DEFAULT_SPATIAL_VALUES)[0]
		* data.mapper.scale)

	target_pos = nudged_grid_pos(data.geometry, nudge_dist, use_world_space=False)

	snapped_coord = data.mapper.snap_to_block_coordinate(target_pos, grid_size)

	nudge_vec = snapped_coord - data.geometry.grid_pos

	return HandlerResult(
		position=snapped_coord.to_tuple(),
		rotation=None,
		is_decoupled=False,
		nudge_offset=nudge_vec.to_tuple(),
	)


def handle_door(data: ScanData) -> Optional[HandlerResult]:
	"""Calculates spawn position for doors, ignoring thin rim faces."""
	# Area filter 0.5 discards the thin rims along the side of the door
	if data.poly.area < 0.5:
		return None

	# Treat bottom-half door faces as the front reference when orienting the asset
	direction_override = (
		MaterialDirection.FRONT
		if data.material.direction_suffix == "_bottom"
		else None
	)

	# 0.09375 is to move position inwards by half the thickness of the door to be at the doors center pivot
	nudge_dist = 0.09375 * data.mapper.scale
	target_pos = nudged_grid_pos(data.geometry, nudge_dist, use_world_space=False)
	nudge_vec = target_pos - data.geometry.grid_pos

	return HandlerResult(
		position=target_pos.to_tuple(),
		rotation=None,
		is_decoupled=False,
		direction_override=direction_override,
		nudge_offset=nudge_vec.to_tuple(),
	)


def handle_trapdoor(data: ScanData) -> Optional[HandlerResult]:
	"""Calculates spawn position for trapdoors, ignoring thin rim faces."""
	# Area filter 0.5 discards the thin rims along the side of the trapdoor
	if data.poly.area < 0.5:
		return None

	# 0.09375 is same for as the door handler: Move to trapdoor center
	nudge_dist = 0.09375 * data.mapper.scale
	target_pos = nudged_grid_pos(data.geometry, nudge_dist, use_world_space=False)

	nudge_vec = target_pos - data.geometry.grid_pos

	return HandlerResult(
		position=target_pos.to_tuple(),
		rotation=calculate_face_rotation(data, is_top=True),
		is_decoupled=False,
		nudge_offset=nudge_vec.to_tuple()
	)


def handle_rod(data: ScanData) -> Optional[HandlerResult]:
	"""
	Calculate position & orientation for elongated blocks (e.g. torches, levers, end rods),
	using their dominant vertical face.

	Only uses the faces that are not the top, bottom, or small base details of the block,
	only the sides of the longest faces
	"""
	uv_extents = get_uv_extents(data.poly, data.uv_layer)
	_, uv_bitangent = data.uv_vectors

	if not uv_extents or not uv_bitangent:
		return None

	# Only process the long vertical faces
	uv_width, uv_height = uv_extents
	if uv_height <= uv_width:
		return None

	x_axis, y_axis, z_axis = build_orthonormal_basis(
		data.geometry.world_normal, uv_bitangent, data.mapper.grid_to_world
	)
	rot_matrix = Matrix((x_axis, y_axis, z_axis)).transposed()

	if "lever" in data.material.mat_block_id:
		# The exported lever mesh carries a fixed X-axis orientation offset;
		# keep this correction coupled to the source asset's orientation.
		rot_matrix @= LEVER_ROT_MATRIX

	# 0.125 is to move position inwards by half the thickness (4-pixels) of the block to be at blocks center
	nudge_dist = 0.125 * data.mapper.scale
	target_pos = nudged_grid_pos(data.geometry, nudge_dist, use_world_space=True)

	return HandlerResult(
		position=target_pos.to_tuple(),
		rotation=rot_matrix.to_euler(),
		is_decoupled=True
	)


def handle_chests(data: ScanData) -> Optional[HandlerResult]:
	"""Calculates placement using the deterministic front face of a chest."""
	if any(
		kw in data.material.mat_base for kw in _CHEST_IGNORED_KEYWORDS
		) or data.material.mat_base.endswith("_left"):
		# Only process the deterministic front face
		# For double chests, the right front face (will offset later)
		return None

	_, uv_bitangent = data.uv_vectors
	if not uv_bitangent:
		return None

	x_axis, y_axis, z_axis = build_orthonormal_basis(
		data.geometry.world_normal, uv_bitangent, data.mapper.grid_to_world
	)
	custom_rot = Matrix((x_axis, y_axis, z_axis)).transposed()

	# Push 'front' face (0.4375) to center of chest
	nudge_dist = 0.4375 * data.mapper.scale
	target_pos = nudged_grid_pos(data.geometry, nudge_dist, use_world_space=True)

	if "double_chest" in data.material.mat_block_id:
		# Shift the 'right front' face (0.46997) to the left so it aligns with the center of the double chest
		target_pos += data.geometry.world_normal.cross(uv_bitangent).normalized() * (
			0.46997 * data.mapper.scale
		)

	return HandlerResult(
		position=target_pos.to_tuple(),
		rotation=custom_rot.to_euler(),
		is_decoupled=True
	)


def handle_billboard(data: ScanData) -> Optional[HandlerResult]:
	"""
	Calculates placement for billboard assets like flowers/saplings.
	Applies a 45 degree rotation offset to cancel out the cross geometry.
	"""
	uv_tangent, uv_bitangent  = data.uv_vectors
	custom_rot = None

	if uv_tangent and uv_bitangent:
		z_axis, x_axis = uv_bitangent, uv_tangent
		y_axis = z_axis.cross(x_axis).normalized()
		rot = Matrix((x_axis, y_axis, z_axis)).transposed()
		custom_rot = (rot @ ROT_45_Z).to_euler()

	return HandlerResult(
		position=data.geometry.world_pos.to_tuple(),
		rotation=custom_rot,
		is_decoupled=True
	)


def handle_one_face_up(data: ScanData) -> Optional[HandlerResult]:
	return HandlerResult(
		position=data.geometry.world_pos.to_tuple(),
		rotation=calculate_face_rotation(data, is_top=True),
		is_decoupled=True
	)


def handle_one_face_forward(data: ScanData) -> Optional[HandlerResult]:
	return HandlerResult(
		position=data.geometry.world_pos.to_tuple(),
		rotation=calculate_face_rotation(data, is_front=True),
		is_decoupled=True
	)


def handle_no_change(data: ScanData) -> Optional[HandlerResult]:
	return HandlerResult(
		position=data.geometry.world_pos.to_tuple(),
		rotation=None,
		is_decoupled=True
	)


# =============================================================================
# HANDLER DISPATCHER
# =============================================================================
# Certain blocks require specific cases/calculation for more accurate placement and orientation.
# The following functions determine the appropriate handler based on the block's ID and characteristics.

def get_special_type(mat_block_id: str) -> SpecialBlockType:
	"""Determines the spatial handler based on the block ID."""
	if mat_block_id.endswith("_door"):
		return SpecialBlockType.DOOR

	if mat_block_id.endswith("_trapdoor"):
		return SpecialBlockType.TRAPDOOR

	if mat_block_id.endswith(("torch", "torch_off")) or any(
		x in mat_block_id for x in cfg.IS_ROD_LIKE):
		return SpecialBlockType.ROD_LIKE

	if "chest" in mat_block_id:
		return SpecialBlockType.CHEST

	pattern_map = (
		(cfg.FORCED_STANDARD_BLOCKS, SpecialBlockType.STANDARD),
		(cfg.IS_BILLBOARD, SpecialBlockType.BILLBOARD),
		(cfg.ONE_FACE_UP, SpecialBlockType.ONE_FACE_UP),
		(cfg.ONE_FACE_FORWARD, SpecialBlockType.ONE_FACE_FORWARD),
		(cfg.NO_CHANGE, SpecialBlockType.NO_CHANGE),
	)

	for patterns, block_type in pattern_map:
		# 1. Exact match
		if mat_block_id in patterns:
			return block_type

		# 2. Block Variant Match: Check if it's a variant.
		# We skip FORCED_STANDARD_BLOCKS here because FORCED_STANDARD_BLOCKS is intended to
		# override default prefix/suffix rule-matching.
		if block_type == SpecialBlockType.STANDARD:
			continue

		for pat in patterns:
			# Detects normal variants (e.g. 'lantern_')
			if mat_block_id.startswith(pat + "_") or mat_block_id.endswith("_" + pat):
				return block_type

			# Detects plant stages (e.g. 'wheat_stage6')
			if mat_block_id.startswith(pat):
				remainder = mat_block_id[len(pat):]
				if remainder.isdigit():
					return block_type

	return SpecialBlockType.STANDARD


SPECIAL_HANDLERS = {
	SpecialBlockType.DOOR: handle_door,
	SpecialBlockType.TRAPDOOR: handle_trapdoor,
	SpecialBlockType.ROD_LIKE: handle_rod,
	SpecialBlockType.BILLBOARD: handle_billboard,
	SpecialBlockType.ONE_FACE_UP: handle_one_face_up,
	SpecialBlockType.ONE_FACE_FORWARD: handle_one_face_forward,
	SpecialBlockType.CHEST: handle_chests,
	SpecialBlockType.NO_CHANGE: handle_no_change,
	SpecialBlockType.STANDARD: handle_standard
}
