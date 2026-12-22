import collections
from dataclasses import dataclass
from typing import List, Optional, Tuple, Union

from bpy.types import MeshPolygon, MeshUVLoopLayer, MeshVertices, Object
from mathutils import Matrix, Vector

from . import meshswap_config as cfg
from .debug import debug_log
from .models import GridSpaceMapper, PreProcessedMaterial

# =============================================================================
# STATIC MATH & EVALUATION CONSTANTS
# =============================================================================

_WORLD_AXES = (Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1)))
VEC_UP_Z = Vector((0, 0, 1))
VEC_DOWN_Y = Vector((0, -1, 0))


_DEGENERATE_EPS_SQ = 1e-8
_DEGENERATE_AREA_EPS = 1e-8


# Orientation voting multipliers for calculate_grid_orientation()
_WEIGHT_DETAIL = 0.1  # Skipped / billboard detail faces (prevent diagonal skew)
_WEIGHT_STANDARD = 1.0  # Default materials without directional suffixes
_WEIGHT_DIRECTIONAL = 3.0  # Cardinal directional faces (_top, _bottom, _side, _front, _back)


# =============================================================================
# Dataclasses
# =============================================================================

@dataclass
class AxisBin:
	"""Used in grid estimation to group co-planar polygon areas."""

	direction: Vector
	total_area: float


# =============================================================================
# MATRIX HELPERS
# =============================================================================

def get_rot_matrix(matrix: Matrix) -> Matrix:
	"""
	Strips the translation (location) from a 4x4 matrix, returning a
	3x3 rotation/scale matrix.
	"""
	return matrix.to_3x3()


def get_transform_matrix(matrix: Matrix) -> Matrix:
	"""
	Converts a 3x3 rotation/scale matrix into a 4x4 transformation
	matrix with zero translation
	"""
	return matrix.to_4x4()


def scale_vector(vec: Vector, scale: Union[int, float, Vector]) -> Vector:
	"""Scales a vector by a scalar or another vector.
	Args:
		vec (Vector): The vector to scale.
		scale (Union[int, float, Vector]): The scalar or vector to scale by.
	Returns:
		Vector: The scaled vector.
	"""
	if isinstance(scale, (int, float)):
		return vec * scale
	return Vector(a * b for a, b in zip(vec, scale))

# =============================================================================
# GRID & COORDINATE CALCULATIONS
# =============================================================================

def _get_material_orientation_weights(
	pre_processed_mats: Optional[List[PreProcessedMaterial]],
) -> List[float]:
	"""
	Computes per-material-slot area weights for grid orientation voting.

	Skipped and billboard detail materials are down-weighted first so diagonal
	cross planes do not skew Grid Space, while directional block faces
	(_top, _side, etc.) are boosted so axis-aligned faces dominate.
	"""
	if not pre_processed_mats:
		return []

	weights: List[float] = []
	for proc_mat in pre_processed_mats:
		mat_ctx = proc_mat.material

		if (
			mat_ctx.mat_block_id in cfg.SKIPPED_BLOCK_IDS
			or mat_ctx.mat_base in cfg.SKIPPED_MAT_BASES
			or proc_mat.spec_type == cfg.SpecialBlockType.BILLBOARD
		):
			weights.append(_WEIGHT_DETAIL)
		elif mat_ctx.direction_type is not None:
			weights.append(_WEIGHT_DIRECTIONAL)
		else:
			weights.append(_WEIGHT_STANDARD)

	return weights


def calculate_grid_orientation(
	obj: Object,
	sample_polys: List[MeshPolygon],
	pre_processed_mats: Optional[List[PreProcessedMaterial]] = None,
) -> Matrix:
	"""
	Determines the dominant Right/Forward/Up orientation of the geometry in World Space.

	Uses area-weighted normal voting (adjusted by material directional reliability)
	to cluster surface normals into dominant directional bins. Constructs a right-handed
	orthogonal coordinate frame so culled or missing faces do not skew the Grid Space
	axes. Also, allows placement of blocks to perfectly match the original geometry
	regardless of the transformation of the original object (applied or not applied).

	Returns:
		A 3x3 Matrix representing the Right/Forward/Up vectors (Rotation & Scale) of the estimated Grid Space.
	"""

	world_matrix = get_rot_matrix(obj.matrix_world)
	mat_weights = _get_material_orientation_weights(pre_processed_mats)
	mat_count = len(mat_weights)
	axis_bins: List[AxisBin] = []

	# Aggregate roughly parallel normals into directional bins, weighted by polygon area
	# and material reliability. (> 0.99 float tolerance)
	# Opposite normals are intentionally treated as the same axis.
	for poly in sample_polys:
		poly_normal = (world_matrix @ poly.normal).normalized()
		if poly_normal.length_squared < 0.5:
			continue

		mat_idx = poly.material_index
		weight = mat_weights[mat_idx] if 0 <= mat_idx < mat_count else _WEIGHT_STANDARD
		weighted_area = poly.area * weight

		matching_bin = next(
			(bin for bin in axis_bins if abs(bin.direction.dot(poly_normal)) > 0.99),
			None,
		)

		if matching_bin:
			matching_bin.total_area += weighted_area
		else:
			axis_bins.append(AxisBin(direction=poly_normal, total_area=weighted_area))

	if not axis_bins:
		# No valid polygons found, fallback to world axes
		return Matrix.Identity(3)

	axis_bins.sort(key=lambda bin: bin.total_area, reverse=True)

	primary_dir = axis_bins[0].direction

	# Find orthogonal secondary direction (< 0.1 dot product indicates perpendicular
	# float-point error tolerance)
	secondary_dir = next(
		(bin.direction for bin in axis_bins[1:] if abs(primary_dir.dot(bin.direction)) < 0.1),
		None,
	)

	if not secondary_dir:
		# Flat geometry provides only one meaningful direction; align the secondary
		# axis to the first valid face's UV U-tangent to construct a stable perpendicular.
		# Falling back to world axes if non found.
		active_uv = obj.data.uv_layers.active
		uv_layer = getattr(active_uv, "data", active_uv) if active_uv else None
		if uv_layer:
			for poly in obj.data.polygons:
				uv_tangent, _ = get_uv_vectors(obj, obj.data.vertices, obj.matrix_world, poly, uv_layer)
				if not uv_tangent:
					continue

				ortho_tangent = uv_tangent - (primary_dir * uv_tangent.dot(primary_dir))
				if ortho_tangent.length_squared > 1e-6:
					secondary_dir = ortho_tangent.normalized()
					break

	if not secondary_dir:
		# Fallback when UVs are missing or degenerate: pick the world axis least aligned with primary_dir
		best_orthogonal = max((axis.cross(primary_dir) for axis in _WORLD_AXES), key=lambda v: v.length_squared)
		secondary_dir = best_orthogonal.normalized()

	third_dir = primary_dir.cross(secondary_dir).normalized()

	# Orient the basis toward world axes for consistency and to prevent
	# arbitrary sign flips between separate object evaluations.
	evaluated_axes = [primary_dir, secondary_dir, third_dir]

	def get_closest_axis(target_vec: Vector) -> Vector:
		"""Return the remaining basis vector most aligned with target global axis."""
		best_axis = max(evaluated_axes, key=lambda axis: abs(axis.dot(target_vec)))
		evaluated_axes.remove(best_axis)
		return best_axis if best_axis.dot(target_vec) > 0 else -best_axis

	aligned_z = get_closest_axis(_WORLD_AXES[2])
	aligned_y = get_closest_axis(_WORLD_AXES[1])
	aligned_x = evaluated_axes[0]

	if aligned_x.dot(_WORLD_AXES[0]) < 0:
		aligned_x = -aligned_x

	# Preserve a right-handed coordinate system after axis alignment.
	if aligned_x.cross(aligned_y).dot(aligned_z) < 0:
		aligned_x = -aligned_x

	grid_basis = Matrix((aligned_x, aligned_y, aligned_z)).transposed()

	# Suppress floating-point noise when the result is effectively identity.
	identity = Matrix.Identity(3)
	is_effectively_identity = all(
		abs(grid_basis[i][j] - identity[i][j]) < 0.001
		for i in range(3)
		for j in range(3)
	)

	return identity if is_effectively_identity else grid_basis


def calculate_subgrid_offset(
	sample_polys: List[MeshPolygon], local_to_grid_transform: Matrix, global_scale: float
) -> Vector:
	"""
	Determines the geometry's sub-grid translation (Finds how far the mesh is shifted off the standard
	half-block grid in Grid Space) so block snapping stays aligned with the original geometry.

	Only a bounded polygon sample set is examined so very large meshes
	do not make phase detection expensive.
	"""
	# A face center sits on a block edge (0.0) along one axis and on a block center (0.5)
	# along the other two. Using modulo 0.5 (scaled) collapses both to the same shift value.
	step = 0.5 * global_scale
	phases = [local_to_grid_transform @ p.center for p in sample_polys]

	def get_mode(values):
		# Four decimal places suppresses tiny export/floating-point differences
		# without changing the meaningful sub-grid phase.
		return collections.Counter(
			round(v % step, 4) for v in values
		).most_common(1)[0][0]

	xs, ys, zs = zip(*phases)
	return Vector((get_mode(xs), get_mode(ys), get_mode(zs)))


def build_orthonormal_basis(
	forward_vector: Vector,
	up_vector: Vector,
	fallback_rot: Matrix,
	debug_level: Optional[int] = None,
) -> Tuple[Vector, Vector, Vector]:
	"""
	Construct an orthonormal right-handed basis (orientation transform) from forward and up vectors.

	If the vectors are nearly parallel, their cross product becomes numerically
	unstable, so the fallback rotation provides a deterministic World Space orientation.
	"""
	z_axis = up_vector.normalized()
	y_axis = -forward_vector.normalized()

	# Blender uses -Y as the forward direction for the rotations produced here.
	if abs(y_axis.dot(z_axis)) > 0.99:
		# A dot product above 0.99 means the vectors (Forward and Up) are closely
		# parallel, which is too unstable for reliable basis construction.
		debug_log(debug_level, f"Parallel vectors for {forward_vector} and {up_vector}. Re-aligning to Grid Space")

		alternate_up = fallback_rot @ VEC_UP_Z

		# When the alternate up vector is also too close to the current up axis,
		# use the fallback's -Y direction to avoid constructing a degenerate basis.
		is_aligned_with_up = abs(z_axis.dot(alternate_up)) > 0.5
		y_axis = (fallback_rot @ VEC_DOWN_Y
				if is_aligned_with_up
				else alternate_up)

	x_axis = y_axis.cross(z_axis).normalized()
	y_axis = z_axis.cross(x_axis).normalized()

	return x_axis, y_axis, z_axis


# --- GRID SPACE MAPPING ---

def _is_degenerate_polygon(poly: MeshPolygon) -> bool:
	"""Returns True if a mesh polygon has near-zero area or a collapsed normal."""
	return poly.area <= _DEGENERATE_AREA_EPS or poly.normal.length_squared <= _DEGENERATE_EPS_SQ


def _sample_polygons(obj: Object, max_samples: int = 1000) -> List[MeshPolygon]:
	"""Returns up to `max_samples` evenly spaced polygons across the mesh."""
	valid_polys = [poly for poly in obj.data.polygons if not _is_degenerate_polygon(poly)]
	poly_count = len(valid_polys)
	if poly_count == 0:
		return []

	stride = max(1, poly_count // max_samples)
	sample_polys = [valid_polys[idx] for idx in range(0, poly_count, stride)]
	return sample_polys


def build_grid_mapper(
	obj: Object, pre_processed_mats: Optional[List[PreProcessedMaterial]] = None
) -> Optional[GridSpaceMapper]:
	"""Constructs the translation layer between Blender World Space and the Abstract Grid."""
	sample_polys = _sample_polygons(obj)
	if not sample_polys:
		return None

	world_matrix = obj.matrix_world
	global_scale = world_matrix.to_scale().x
	if any(axis <= _DEGENERATE_AREA_EPS for axis in world_matrix.to_scale()):
		return None

	grid_to_world = calculate_grid_orientation(obj, sample_polys, pre_processed_mats)
	world_to_grid = grid_to_world.inverted()

	local_to_grid_transform = get_transform_matrix(world_to_grid) @ world_matrix
	subgrid_offset = calculate_subgrid_offset(sample_polys, local_to_grid_transform, global_scale)

	return GridSpaceMapper(
		scale=global_scale,
		subgrid_offset=subgrid_offset,
		grid_to_world=grid_to_world,
		world_to_grid=world_to_grid,
		local_to_grid_transform=local_to_grid_transform,
	)


# =============================================================================
# UV & VECTOR TANGENT CALCULATIONS
# =============================================================================

def get_uv_loop_indices(poly: MeshPolygon, uv_layer: MeshUVLoopLayer) -> Optional[Tuple[int, int, int]]:
	"""
	Identifies bottom-left, bottom-right, and top-right loop indices.

	Returns:
		A tuple of loop indices (bl, br, tr) or None if the face is degenerate or non-rectangular.
	"""
	# Extract (loop_index, u, v) for every loop in the polygon face
	uv_entries: List[Tuple[int, float, float]] = [
		(idx, uv_layer[idx].uv.x, uv_layer[idx].uv.y)
		for idx in poly.loop_indices
	]

	_, u_vals, v_vals = zip(*uv_entries)

	# Find bounding box limits in 2D UV space
	min_u, max_u = min(u_vals), max(u_vals)
	min_v, max_v = min(v_vals), max(v_vals)

	bl = br = tr = None
	eps = 1e-6
	for loop_idx, u, v in uv_entries:
		# Bottom-Left: lowest X and lowest Y
		if abs(u - min_u) < eps and abs(v - min_v) < eps:
			bl = loop_idx
		# Bottom-Right: highest X and lowest Y
		elif abs(u - max_u) < eps and abs(v - min_v) < eps:
			br = loop_idx
		# Top-Right: highest X and highest Y
		elif abs(u - max_u) < eps and abs(v - max_v) < eps:
			tr = loop_idx

	return (bl, br, tr) if None not in (bl, br, tr) else None


def get_uv_vectors(
		obj: Object,
		mesh_vertices: MeshVertices,
		world_matrix: Matrix,
		poly: MeshPolygon,
		uv_layer: MeshUVLoopLayer
) -> Tuple[Optional[Vector], Optional[Vector]]:
	"""
	Calculates World-Space Tangent (U) and Bitangent (V) vectors mapping from face's UV space to 3D coordinate space.
	Resolves which 3D direction a block's texture is physically oriented toward.

	Returns:
		A tuple of (tangent, bitangent) vectors or (None, None) if calculation fails.
	"""
	loop_indices = get_uv_loop_indices(poly, uv_layer)
	if not loop_indices:
		return None, None

	loop_bl, loop_br, loop_tr = loop_indices
	obj_data = obj.data

	# Map 2D UV coordinates for each corner
	uv_origin_BL, uv_u_target_BR, uv_v_target_TR = (
		uv_layer[idx].uv for idx in (loop_bl, loop_br, loop_tr)
	)

	# Map corresponding 3D World Space positions for each corner
	pos_origin_BL, pos_u_target_BR, pos_v_target_TR = (
		world_matrix @ mesh_vertices[obj_data.loops[idx].vertex_index].co
		for idx in (loop_bl, loop_br, loop_tr)
	)

	edge_delta_u = pos_u_target_BR - pos_origin_BL	# 3D vector along U (bottom edge)
	edge_delta_v = pos_v_target_TR - pos_origin_BL	# 3D vector along V (diagonal edge)

	uv_delta_u = uv_u_target_BR - uv_origin_BL		# 2D UV change along U-axis
	uv_delta_v = uv_v_target_TR - uv_origin_BL		# 2D UV change along V-axis

	# Compute determinant
	det = (uv_delta_u.x * uv_delta_v.y) - (uv_delta_u.y * uv_delta_v.x)
	if abs(det) < 1e-8:
		# Near zero indicates collinear or degenerate UVs;
		# using the resulting vectors would
		# produce unstable orientations, they are unreliable, skip
		return None, None

	scale_factor = 1.0 / det

	tangent = (
		edge_delta_u * uv_delta_v.y - edge_delta_v * uv_delta_u.y
	) * scale_factor

	bitangent = (
		edge_delta_v * uv_delta_u.x - edge_delta_u * uv_delta_v.x
	) * scale_factor

	tangent = tangent.normalized() if tangent.length_squared > 0 else None
	bitangent = bitangent.normalized() if bitangent.length_squared > 0 else None

	return tangent, bitangent


def get_uv_extents(poly: MeshPolygon, uv_layer: MeshUVLoopLayer) -> Optional[Tuple[float, float]]:
	"""
	Returns the width and height of a face's UV bounds
	Only used by handle_rod handler to determine the 'Up' direction of block.
	"""
	if not uv_layer:
		return None

	u_coords, v_coords = zip(
		*((uv_layer[idx].uv.x, uv_layer[idx].uv.y) for idx in poly.loop_indices)
	)

	uv_width = max(u_coords) - min(u_coords)
	uv_height = max(v_coords) - min(v_coords)

	return (uv_width, uv_height)
