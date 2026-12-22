from dataclasses import dataclass, field, fields
from enum import Enum
from typing import Callable, Dict, List, Optional, Set, Tuple, Union

from bpy.types import (
	Collection,
	Context,
	Material,
	MeshPolygon,
	MeshUVLoopLayer,
	MeshVertices,
	Object,
)
from mathutils import Euler, Matrix, Vector

from .meshswap_config import MaterialDirection, SpecialBlockType

# =============================================================================
# CUSTOM PROPERTY ACCESSORS
# =============================================================================

def get_meshswap_props(item: Union[Collection, Object]) -> dict:
	"""
	Retrieves MeshSwap custom properties from a Blender Collection or Object.
	Supports both PropertyGroup and legacy root-level properties.

	Args:
		item: A Blender Collection or Object.

	Returns:
		A dictionary of custom properties if present.
	"""
	props = {}

	# 1. Gather modern PropertyGroup (IDPropertyGroup -> dict)
	modern_props = item.get("meshswap_props")
	if modern_props:
		if hasattr(modern_props, "to_dict"):
			props.update(modern_props.to_dict())
		elif hasattr(modern_props, "items"):
			props.update(dict(modern_props.items()))
		else:
			props.update(dict(modern_props))

	# 2. Merge legacy root properties (only if not already defined by modern PropertyGroup)
	for key, val in item.items():
		if key.startswith("_") or key == "meshswap_props":
			continue
		lower_key = key.lower()
		if lower_key not in props:
			props[lower_key] = val

	return props


# =============================================================================
# ASSET SOURCE
# =============================================================================

# --- Enums ---
class AssetSourceType(Enum):
	"""
	The type of asset being spawned from the external library.

	- `OBJECT`: A single Blender Object datablock.
	- `COLLECTION`: A Blender Collection datablock containing multiple objects.
	"""
	OBJECT = 'OBJECT'
	COLLECTION = 'COLLECTION'


# =============================================================================
# GEOMETRY, GRID SPACE & SCANNING
# =============================================================================

# --- Grid & Orientation ---
@dataclass
class GridSpaceMapper:
	"""
	Converts coordinates between Blender's World/Object Local Space and an temporary "straightened-out"
	coordinate space (Minecraft Grid Space).

	Imported worlds models can be rotated or moved (by exporter or user)
	(transformation applied or not) off a `whole number` grid in Blender.
	Grid Space is the space where the object is unrotated, where each block is perfectly aligned again,
	so everything lies/aligns on a perfect straight x/y/z line space keeping the object's world position.
	Regardless if the object's transformation has been applied or not.

	Because an object might also be shifted off standard grid steps (e.g. moved by
	0.15 units), `subgrid_offset` caculates and saves that shift for snapping.

	Example (scale = 1.0, grid_size = 1.0):
		If the mesh is shifted by `(0.15, 0.0, 0.25)`, a face at `(1.4, 0.2, 3.3)`
		becomes `(1.25, 0.2, 3.05)` after subtracting the offset, rounds to
		`(1.0, 0.0, 3.0)`, and snaps to `(1.15, 0.0, 3.25)` once re-applied.

	Attributes:
		scale: Global scale factor of the object.
		subgrid_offset: Saved shift offset from the per half-block grid space so snapped blocks stay
			aligned with the original mesh.
		grid_to_world: 3x3 rotation matrix (Grid Space -> World Space).
		world_to_grid: 3x3 rotation matrix (World Space -> Grid Space).
		local_to_grid_transform: 4x4 transform matrix (Local Space -> Grid Space).
	"""

	scale: float
	subgrid_offset: Vector

	grid_to_world: Matrix  # 3x3: Grid Space -> World Space (Orientation only)
	world_to_grid: Matrix  # 3x3: World Space -> Grid Space (Orientation only)
	local_to_grid_transform: Matrix  # 4x4: Local Space -> Grid Space (Position, Rotation, Scale)

	def local_to_grid_pos(self, local_pos: Vector) -> Vector:
		"""Transforms a position from Local Space into Grid Space."""
		return self.local_to_grid_transform @ local_pos

	def world_to_grid_normal(self, world_normal: Vector) -> Vector:
		"""Transforms a normal from World Space into Grid Space."""
		return (self.world_to_grid @ world_normal).normalized()

	def grid_to_world_pos(self, grid_pos: Tuple[float, float, float]) -> Vector:
		"""Transforms a position from Grid Space into World Space."""
		return self.grid_to_world @ Vector(grid_pos)

	def snap_to_block_coordinate(self, grid_pos: Vector, grid_size: float = 1.0) -> Vector:
		"""
		Snaps a floating-point Grid Space position to the nearest exact block increment,
		re-applying the sub-grid offset so the new asset overlaps the original geometry.

		When the grid size is exactly 1.0, integer rounding avoids an otherwise
		unnecessary divide/multiply cycle and removes a source of floating-point noise.
		"""
		rel_pos = grid_pos - self.subgrid_offset

		if grid_size == 1.0:
			snapped = Vector((round(rel_pos.x), round(rel_pos.y), round(rel_pos.z)))
		else:
			snapped = Vector(
				(
					round(rel_pos.x / grid_size) * grid_size,
					round(rel_pos.y / grid_size) * grid_size,
					round(rel_pos.z / grid_size) * grid_size,
				)
			)

		return snapped + self.subgrid_offset


# --- Material & Polygon Metadata ---
@dataclass
class MaterialNameContext:
	"""Holds the raw, base, overridden, and normalized block ID representations of a material."""
	mat_raw: str                # Raw material name (e.g. 'minecraft_block-furnace_top.001')
	mat_base: str               # Extensions stripped (e.g. 'furnace_top')
	mat_block_id: str           # Fully normalized block identifier (e.g. 'furnace')
	direction_suffix: Optional[str] = None  # Exact directional suffix extracted from mat_base (e.g. '_west', '_top')
	direction_type: Optional[MaterialDirection] = None  # Directional category (FRONT, BACK, TOP, BOTTOM, SIDE)


@dataclass
class FaceGeometry:
	"""Geometric properties of a scanned polygon."""
	# --- Spatial Data ---
	world_pos: Vector           # Position in World Space
	world_normal: Vector        # Normal in World Space
	grid_pos: Vector            # Position in Grid Space
	grid_normal: Vector         # Normal in Grid Space

	# --- Orientation Data (UV Space) ---
	uv_u_tangent: Optional[Vector] = None    # 3D vector representing the UV 'U' (Horizontal) axis
	uv_v_bitangent: Optional[Vector] = None  # 3D vector representing the UV 'V' (Vertical) axis


@dataclass
class FaceStruct:
	"""Data container of a single polygon for orientation and placement calculation."""
	material: MaterialNameContext
	geometry: FaceGeometry

	# --- Grid / Placement Data ---
	grid_coord: Tuple[float, float, float] = (0, 0, 0) # The grid coordinate
	target_world_pos: Vector = field(default_factory=lambda: Vector((0, 0, 0))) # World Space spawn location for asset derived from this polygon
	custom_rotation: Optional[Euler] = None  # If the handler calculated a specific rotation (e.g. Torches)
	is_decoupled: bool = False  # True if handler bypasses grid snapping and uses exact positioning
	nudge_offset: Tuple[float, float, float] = (0.0, 0.0, 0.0) # Grid Space surface-to-center offset from handler


	# --- Polygon Metadata ---
	poly_index: int = -1        # Original Blender polygon index
	poly_area: Optional[float] = None
	special_type: SpecialBlockType = SpecialBlockType.STANDARD  # Tag for special handling
	canonical_name: Optional[str] = None
	is_ignored: bool = False


# --- Spatial Clustering ---
@dataclass
class GridBlockGroup:
	"""Groups faces assigned to the same Grid Space coordinate."""
	location: Tuple[float, float, float]
	faces: List[FaceStruct] = field(default_factory=list)


# --- Handler & Pre-Processing Payloads ---
@dataclass
class ScanData:
	"""Context payload for geometry handlers to evaluate spatial snapping."""

	material: MaterialNameContext
	geometry: FaceGeometry
	mapper: GridSpaceMapper

	obj: Object
	poly: MeshPolygon
	mesh_vertices: MeshVertices  # Cached property reference for performance

	uv_layer: Optional[MeshUVLoopLayer]
	uv_vectors: Tuple[Optional[Vector], Optional[Vector]]  # (tangent, bitangent)

	exporter: str


@dataclass
class HandlerResult:
	"""Transformation context returned by SpecialBlockType Handler functions."""

	position: Tuple[float, float, float]  # The grid-snapped coordinate (x, y, z)
	rotation: Optional[Euler]  # A custom rotation override (if any)
	is_decoupled: bool  # If True, the position is not bound to the grid alignment logic
	direction_override: Optional[MaterialDirection] = (
		None  # Overrides the face's directional category (e.g. door '_bottom' -> FRONT)
	)
	nudge_offset: Tuple[float, float, float] = (
		0.0,
		0.0,
		0.0,
	)  # Grid Space offset from face surface toward block center


@dataclass
class PreProcessedMaterial:
	"""Binds a material to its corresponding MaterialNameContext and spatial handler."""

	material: MaterialNameContext
	spec_type: SpecialBlockType
	handler: Optional[Callable[[ScanData], Optional[HandlerResult]]] = None


# =============================================================================
# ASSET CONFIGURATION
# =============================================================================

@dataclass
class AssetProperties:
	"""Configuration properties for a library asset."""

	importName: str
	object: Optional[Object] = None  # The Blender Object to be instanced
	collection: Optional[Collection] = None  # The Blender Collection to be instanced

	asset_type: AssetSourceType = AssetSourceType.OBJECT  # Is this asset a single object or a collection?

	# Behavior Flags
	variance: Optional[bool] = None  # TODO: Variance logic will be implemented in a later date.

	# Optional capabilities detected during analysis
	direction_capable: Optional[bool] = None
	imp_has_front: Optional[bool] = None  # Does the asset have a '_front' material?
	imp_has_top: Optional[bool] = None  # Does the asset have a '_top' material?
	imp_has_bottom: Optional[bool] = None
	imp_has_back: Optional[bool] = None
	imp_has_side: Optional[bool] = None

	placement_offset: Vector = field(default_factory=lambda: Vector((0, 0, 0)))  # Local offset for the asset origin
	rotation_offset: Euler = field(default_factory=lambda: Euler((0, 0, 0)))

	cull_materials: Set[str] = field(default_factory=set)  # Faces with these materials will be deleted from

	# Dynamic Material Slots (Loaded from custom props on the asset)
	mat_top: Optional[Material] = None
	mat_bottom: Optional[Material] = None
	mat_side: Optional[Material] = None
	mat_front: Optional[Material] = None
	mat_back: Optional[Material] = None

	# "Legacy" refers to when custom properties are directly applied to the asset
	# Allows users to apply custom properties directly to the asset without using a PropertyGroup.

	def apply_custom_properties(self, source: Union[Object, Collection], overwrite: bool = True) -> None:
		"""Apply supported custom properties from Blender source asset to this config."""
		from .blender_utils import normalize_material_names

		props = get_meshswap_props(source)

		for attr_name, source_val in props.items():
			if not hasattr(self, attr_name):
				continue

			current_val = getattr(self, attr_name)

			# Skip applying if overwrite is False and value is already customized
			if not overwrite:
				if attr_name == "variance" and current_val is not None:
					continue
				if attr_name == "placement_offset" and current_val.length_squared > 0:
					continue
				if (
					attr_name == "rotation_offset"
					and Vector((current_val.x, current_val.y, current_val.z)).length_squared > 0
				):
					continue
				if attr_name == "cull_materials" and current_val:
					continue
				if attr_name not in {"variance", "placement_offset", "rotation_offset", "cull_materials"} and bool(
					current_val
				):
					continue  # Skip applying this property, it is already set

			# Convert old versions of Blender 1/0 integer flags to booleans
			if isinstance(current_val, bool) and isinstance(source_val, int):
				source_val = bool(source_val)

			# --- Assignments ---
			if attr_name == "variance":
				self.variance = bool(source_val)

			elif attr_name == "placement_offset":
				self.placement_offset = Vector(source_val)

			elif attr_name == "rotation_offset":
				self.rotation_offset = Euler(source_val)

			elif attr_name == "cull_materials":
				# Handle Modern CollectionProperty (Extracted as a list of dicts)
				if isinstance(source_val, (list, tuple)):
					self.cull_materials = {
						normalize_material_names(item["material"].name)[1]
						for item in source_val
						if item.get("material")
					}
				# Handle Legacy StringProperty
				elif isinstance(source_val, str):
					self.cull_materials = {m.strip() for m in source_val.split(",") if m.strip()}

			elif attr_name.startswith("mat_"):
				# Handle dynamic Material pointers
				if isinstance(source_val, Material):
					setattr(self, attr_name, source_val)

			else:
				setattr(self, attr_name, source_val)

	def strip_custom_properties(self, obj: Object) -> None:
		"""Removes MCprep-specific custom properties mapped to AssetProperties from the spawned object."""
		if not obj:
			return

		# 1. Strip the modern central PropertyGroup
		if "meshswap_props" in obj:
			del obj["meshswap_props"]

		# 2. Strip any legacy dirrect custom properties on asset
		if not hasattr(self.__class__, "_field_cache"):
			self.__class__._field_cache = {f.name for f in fields(self.__class__)}

		to_remove = [k for k in obj.keys() if not k.startswith("_") and k.lower() in self.__class__._field_cache]  # noqa: SIM118	NOTE: .keys() is necessary

		for k in to_remove:
			del obj[k]


# =============================================================================
# INSTANCING & TRANSFORM
# =============================================================================

@dataclass
class InstanceSpawnConfig:
	"""Final transformation config for spawning the block asset instance."""

	world_location: Vector  # Global coordinates for the instance
	euler_rotation: Optional[Euler] = None  # The finalized rotation of the instance
	scale: Vector = field(
		default_factory=lambda: Vector((1, 1, 1))
	)  # Scale to apply


# =============================================================================
# LIBRARY CACHING & SESSION CONTEXT STRUCTURE
# =============================================================================

# --- Cache ---
@dataclass
class ExternalAssetIndex:
	"""Index of available assets in the linked external .blend file"""
	collections: Set[str] = field(default_factory=set)
	objects: Set[str] = field(default_factory=set)
	path: Optional[str] = None

	def clear(self):
		self.collections.clear()
		self.objects.clear()
		self.path = None

	def is_empty(self) -> bool:
		"""Returns True if the index has no collections or objects registered"""
		return not self.collections and not self.objects


@dataclass
class LoadedAssetsCache:
	"""Cache that maps normalized base names to already appended assets."""
	failed: Set[str] = field(default_factory=set) # Set of names confirmed missing from library
	objects: Dict[str, Optional[Object]] = field(default_factory=dict) # Maps normalized -> Real Object
	collections: Dict[str, Optional[Collection]] = field(default_factory=dict) # Maps normalized -> Real Collection

	def clear(self) -> None:
		self.failed.clear()
		self.objects.clear()
		self.collections.clear()

	def get_object(self, name: str) -> Optional[Object]:
		from .blender_utils import normalize_asset_name
		return self.objects.get(name) or self.objects.get(normalize_asset_name(name))

	def get_collection(self, name: str) -> Optional[Collection]:
		from .blender_utils import normalize_asset_name
		return self.collections.get(name) or self.collections.get(normalize_asset_name(name))

	@classmethod
	def build(cls, exclude_col: Collection) -> 'LoadedAssetsCache':
		"""
		Indexes the assets in the exclude collection that were
		already imported from the .blend file.
		"""
		from .blender_utils import normalize_asset_name

		cache = cls()

		for obj in exclude_col.objects:
			cache.objects[normalize_asset_name(obj.name)] = obj

		for child in exclude_col.children:
			cache.collections[normalize_asset_name(child.name)] = child

		return cache

# --- Context Structure ---
@dataclass
class SwapSession:
	"""Orchestrates shared data and parameters across the meshswap operations."""
	context: Context
	external_lib_index: ExternalAssetIndex
	loaded_assets: LoadedAssetsCache
	exporter: str = ""
	link_assets: bool = False
	dupli_type: str = 'FACES'
	meshswap_join: bool = False
	make_real: bool = False
	use_dupliverts: bool = False
	separate_swapped_faces: bool = False


	def clear(self) -> None:
		if self.loaded_assets:
			self.loaded_assets.clear()


# --- Global Cache Variable ---
external_asset_index = ExternalAssetIndex()
