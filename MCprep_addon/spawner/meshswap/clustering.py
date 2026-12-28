import itertools
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, NamedTuple, Optional, Tuple

import numpy as np
from bpy.types import Mesh, Object
from mathutils import Matrix, Vector

from .models import (
	FaceStruct,
	GridBlockGroup,
	GridSpaceMapper,
)

# =============================================================================
# STATIC MATH
# =============================================================================

# Precomputed tuple of all 27 coordinate offsets for 3x3x3 grid neighborhood checks
_SPATIAL_CELL_OFFSETS = tuple(itertools.product((-1, 0, 1), repeat=3))


# =============================================================================
# DATACLASSES
# =============================================================================

@dataclass
class FaceCluster:
	"""Aggregation data of adjacent faces to calculate block boundaries."""

	centroid: Vector
	count: int
	faces: List[FaceStruct]


# =============================================================================
# MESH TOPOLOGY & BOUNDING-BOX PLACEMENT
# =============================================================================

# Mesh Topology Data Structure
class MeshTopology(NamedTuple):
	"""
	Contiguous NumPy arrays mapping Blender mesh topology and Grid Space geometry.

	Attributes:
		poly_corner_start_idxs:
			Starting index in the global corners array where each polygon's
			corner sequence begins.
		poly_corner_counts:
			Number of vertices/corners each polygon contains.
		corners_vertex_idxs:
			Flat array mapping every loop/corner index to its underlying
			vertex index.
		vertex_coords:
			3D `(x, y, z)` coordinates in Grid Space for every vertex in the mesh.

	Example:
		For two quad faces (**Face 0** and **Face 1**):
		- `poly_corner_start_idxs`: *[**0**, **4**]*
		- `poly_corner_counts`: *[**4**, **4**]*
		- `corners_vertex_idxs`: *[<u>**0, 3, 1, 2**</u>, <u>**7, 5, 6, 4**</u>]*
		- `vertex_coords`: *[<u>**[x, y, z], [x, y, z], [x, y, z], [x, y, z]**</u>, <u>**[x, y, z]...</u>**]*
	"""

	poly_corner_start_idxs: np.ndarray
	poly_corner_counts: np.ndarray
	corners_vertex_idxs: np.ndarray
	vertex_coords: np.ndarray


def _extract_mesh_topology(mesh: Mesh, local_to_grid_transform: Matrix) -> MeshTopology:
	"""
	Extracts polygon corner bounds and Grid Space vertex coordinates into contiguous NumPy arrays.

	Uses Blender's compiled `foreach_get` batch API and transforms vertices from Local Space
	into Grid Space once per mesh so individual clusters can compute grid-aligned bounds
	without RNA iteration or per-cluster matrix overhead.

	Note:
		A Loop represents the "corner" vertex of that specific polygon's topology,
		rather than the raw global vertex geometry directly.

	Example: Two quad faces sharing an edge (merged at two vertices)
		`([Face 0 corner vertices], [Face 1 corner vertices]) == [(0, 1, 2, 3), (4, 5, 6, 7)]`
		Resulting in `poly_corner_start_idxs` equal to `array([0, 4])`.
	"""
	polygon_count = len(mesh.polygons)
	vertex_count = len(mesh.vertices)

	poly_corner_start_idxs = np.empty(polygon_count, dtype=np.int32)
	poly_corner_counts = np.empty(polygon_count, dtype=np.int32)
	mesh.polygons.foreach_get("loop_start", poly_corner_start_idxs)
	mesh.polygons.foreach_get("loop_total", poly_corner_counts)

	corners_vertex_idxs = np.empty(len(mesh.loops), dtype=np.int32)
	mesh.loops.foreach_get("vertex_index", corners_vertex_idxs)

	vertex_coords = np.empty(vertex_count * 3, dtype=np.float32)
	mesh.vertices.foreach_get("co", vertex_coords)
	vertex_coords = vertex_coords.reshape((vertex_count, 3))

	# Transform all Local Space vertices into Grid Space in a single vectorized BLAS pass:
	# For row vectors V, (M_3x3 @ v + t) becomes (V @ M_3x3.T + t).
	grid_mat = np.array([tuple(row) for row in local_to_grid_transform], dtype=np.float32)
	vertex_coords = vertex_coords @ grid_mat[:3, :3].T + grid_mat[:3, 3]

	return MeshTopology(
		poly_corner_start_idxs=poly_corner_start_idxs,
		poly_corner_counts=poly_corner_counts,
		corners_vertex_idxs=corners_vertex_idxs,
		vertex_coords=vertex_coords,
	)


def _compute_faces_bbox_center(
	faces: List[FaceStruct], mesh_topology: MeshTopology, grid_to_world: Matrix
) -> Optional[Vector]:
	"""
	Calculates the Grid Space bounding-box center for a cluster's valid faces,
	nudging each face's corner coordinates inward by its handler offset so
	incomplete or single-face blocks still resolve to the block center,
	then converts the resulting center into World Space via `grid_to_world`.
	"""
	if not faces:
		return None

	poly_corner_start_idxs, poly_corner_counts, corners_vertex_idxs, vertex_coords = mesh_topology

	if len(faces) == 1:
		face = faces[0]
		polygon_index = face.poly_index
		corner_start_offset = poly_corner_start_idxs[polygon_index]
		cluster_vertex_indices = corners_vertex_idxs[
			corner_start_offset : corner_start_offset + poly_corner_counts[polygon_index]
		]
		cluster_vertex_coords = vertex_coords[cluster_vertex_indices]
		if cluster_vertex_coords.size == 0:
			return None

		cluster_vertex_coords = cluster_vertex_coords + np.array(face.nudge_offset, dtype=np.float32)
	else:
		poly_indices = [f.poly_index for f in faces]
		selected_corner_starts = poly_corner_start_idxs[poly_indices]
		selected_corner_counts = poly_corner_counts[poly_indices]
		total_cluster_corners = int(selected_corner_counts.sum())

		if total_cluster_corners == 0:
			return None

		# Build flat corner indices across all faces in the cluster in a single vectorized pass
		corner_offsets = np.arange(total_cluster_corners, dtype=np.int32) - np.repeat(
			np.cumsum(selected_corner_counts) - selected_corner_counts, selected_corner_counts
		)
		cluster_corner_indices = np.repeat(selected_corner_starts, selected_corner_counts) + corner_offsets
		cluster_vertex_indices = corners_vertex_idxs[cluster_corner_indices]

		# Apply each face's Grid Space nudge vector onto its own corner coordinates
		face_nudges = np.array([f.nudge_offset for f in faces], dtype=np.float32)
		corner_nudges = np.repeat(face_nudges, selected_corner_counts, axis=0)
		cluster_vertex_coords = vertex_coords[cluster_vertex_indices] + corner_nudges

	bbox_min = cluster_vertex_coords.min(axis=0)
	bbox_max = cluster_vertex_coords.max(axis=0)
	grid_center = Vector((bbox_min + bbox_max) * 0.5)

	return grid_to_world @ grid_center


def _compute_final_placements(
	valid_clusters: List[FaceCluster], obj: Object, mapper: GridSpaceMapper
) -> List[GridBlockGroup]:
	"""
	Computes the finalized World Space spawn location for each spatial cluster.

	Decoupled clusters use their precomputed handler centroid, while standard grid-aligned
	clusters use the nudged Grid Space bounding-box center converted back to World Space.
	"""
	block_loc_groups: List[GridBlockGroup] = []
	mesh_topology: Optional[MeshTopology] = None

	for cluster in valid_clusters:
		valid_faces = [f for f in cluster.faces if not f.is_ignored]

		# If all geometry in the cluster is ignored, it should not be processed as a placement candidate.
		if not valid_faces:
			continue

		decoupled_face_count = sum(1 for f in valid_faces if f.is_decoupled)
		is_cluster_decoupled = decoupled_face_count > len(valid_faces) / 2

		if is_cluster_decoupled:
			raw_location = cluster.centroid
		else:
			if mesh_topology is None:
				mesh_topology = _extract_mesh_topology(obj.data, mapper.local_to_grid_transform)

			bbox_center = _compute_faces_bbox_center(
				valid_faces,
				mesh_topology,
				mapper.grid_to_world,
			)
			raw_location = bbox_center if bbox_center is not None else cluster.centroid

		# Round to suppress float noise when building coordinate lookup keys
		final_location = Vector(tuple(round(v, 4) for v in raw_location))

		for face in cluster.faces:
			face.target_world_pos = final_location

		block_loc_groups.append(GridBlockGroup(location=final_location.to_tuple(), faces=cluster.faces))

	return block_loc_groups


# =============================================================================
# SPATIAL HASH CLUSTERING
# =============================================================================

def _find_merge_target(
	spatial_hash_grid: Dict[Tuple[int, int, int], List[FaceCluster]],
	current_cell_key: Tuple[int, int, int],
	cluster_centroid: Vector,
	distance_threshold: float,
) -> Optional[FaceCluster]:
	"""
	Finds the closest existing face cluster within the merge distance threshold.
	Checks all 27 neighboring cells so merge selection is independent of cell traversal order.
	"""
	best_cluster: Optional[FaceCluster] = None
	best_dist_sq = distance_threshold * distance_threshold

	# Check the current cell and all 26 surrounding neighboring cells
	for offset_x, offset_y, offset_z in _SPATIAL_CELL_OFFSETS:
		neighbor_cell_key = (
			current_cell_key[0] + offset_x,
			current_cell_key[1] + offset_y,
			current_cell_key[2] + offset_z,
		)

		for candidate_cluster in spatial_hash_grid.get(neighbor_cell_key, ()):
			dist_sq = (cluster_centroid - candidate_cluster.centroid).length_squared
			if dist_sq < best_dist_sq:
				best_dist_sq = dist_sq
				best_cluster = candidate_cluster

	return best_cluster


def _compute_cluster_metrics(faces: List[FaceStruct]) -> Tuple[Vector, int]:
	"""Calculates the average world position and face count for a cluster.
	Returns:
		A tuple containing:
			- The computed centroid Vector of the cluster,
			- The count of active (non-ignored) faces in the cluster.
	"""
	coord_sum = sum((f.target_world_pos for f in faces), Vector())
	return coord_sum / len(faces), len(faces)


def merge_coordinates(
	face_list: List[FaceStruct], obj: Object, mapper: GridSpaceMapper, distance_threshold: float
) -> List[GridBlockGroup]:
	"""
	Merges face positions into spatial block clusters via grid coordinates and distance thresholds.

	Args:
		face_list: A collection of processed face structures to be clustered.
		obj: The source Blender mesh object whose vertex positions define block bounding boxes.
		mapper: Coordinate-space mapper providing Local-to-Grid and Grid-to-World transforms.
		distance_threshold: Maximum distance allowed between face centroids to trigger a cluster merge.

	Returns:
		List of merged GridBlockGroup spatial clusters.
	"""
	active_faces = [f for f in face_list if not f.is_ignored]
	if not active_faces:
		return []

	ignored_faces = [f for f in face_list if f.is_ignored]

	# 1. Group active faces by shared grid coordinates (keep ignored faces out so they cannot hijack merges)
	faces_by_grid = defaultdict(list)
	for face in active_faces:
		faces_by_grid[face.grid_coord].append(face)

	# Build initial face clusters by shared grid coordinates
	initial_clusters: List[FaceCluster] = []
	for faces in faces_by_grid.values():
		centroid, count = _compute_cluster_metrics(faces)
		initial_clusters.append(
			FaceCluster(
				centroid=centroid,
				count=count,
				faces=faces,
			)
		)

	# 2. Spatial Hash Grid Merge
	spatial_hash_grid = defaultdict(list)
	valid_clusters: List[FaceCluster] = []

	for cluster in initial_clusters:
		centroid = cluster.centroid
		cell_key = (
			math.floor(centroid.x / distance_threshold),
			math.floor(centroid.y / distance_threshold),
			math.floor(centroid.z / distance_threshold),
		)
		merging_cluster_target = _find_merge_target(spatial_hash_grid, cell_key, centroid, distance_threshold)

		if not merging_cluster_target:
			spatial_hash_grid[cell_key].append(cluster)
			valid_clusters.append(cluster)
			continue

		# Merge current cluster into matching cluster
		merging_cluster_target.faces.extend(cluster.faces)
		merging_cluster_target.centroid, merging_cluster_target.count = _compute_cluster_metrics(
			merging_cluster_target.faces
		)

	# 3. Ride-Along Pass: Attach ignored faces (e.g. skipped rims/tips) to the nearest valid cluster
	if ignored_faces:
		MAX_SEARCH_DIST_SQ = 1.2**2  # Search radius capable of encompassing a max block diagonal
		ignored_by_grid = defaultdict(list)
		for face in ignored_faces:
			ignored_by_grid[face.grid_coord].append(face)

		for orphan_faces in ignored_by_grid.values():
			orphan_centroid, _ = _compute_cluster_metrics(orphan_faces)
			nearest = min(
				valid_clusters,
				key=lambda cluster: (orphan_centroid - cluster.centroid).length_squared,
			)
			if (orphan_centroid - nearest.centroid).length_squared < MAX_SEARCH_DIST_SQ:
				nearest.faces.extend(orphan_faces)

	# 4. Compute final placement positions
	block_loc_groups = _compute_final_placements(valid_clusters, obj, mapper)

	return block_loc_groups
