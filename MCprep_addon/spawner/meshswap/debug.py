import dataclasses
import json
from enum import Enum
from typing import Optional, Set, Tuple, Union

import bpy
import mathutils
from mathutils import Euler, Matrix, Quaternion, Vector

# MASTER DEBUG SWITCH
# Disable in Production, enable in development
MESHSWAP_ENABLE_DEBUG = True
# =============================================================================
# TYPE ALIASES
# =============================================================================

SerializableType = Union[
	Matrix,
	Vector,
	Euler,
	Quaternion,
	Enum,
	str,
	int,
	float,
	bool,
	None,
	dict,
	list,
	tuple,
	set
]

DebugLevel = Optional[Union[int, bool, Set[int], Tuple[int, ...]]]


# =============================================================================
# DEBUG VALUE LEVELS (bpy.app.debug_value)
# =============================================================================
# -10 : GridSpaceMapper + merge threshold (Stage 1: math_utils)
# -20 : Scanned FaceStruct list           (Stage 2: scanner)
# -30 : Clustered GridBlockGroups         (Stage 3: clustering)
# -40 : Resolved & filtered placements    (Stage 4: candidate_resolver)
# -45 : Filtered placements after culling (Stage 4: candidate_resolver)
# -41 : Candidate scoring/match trace     (Stage 4 verbose logs)
# -42 : Candidate fingerprint trace       (Stage 4 verbose logs)
# -50 : AssetProperties capabilities      (Stage 5: orientation / asset_props)
# -51 : Orientation & basis trace logs    (Stage 5 verbose logs)

# --- Debug Level Assignment Rules: ---

# -10: Stage 1 - Grid Mapping
# -20: Stage 2 - Face & Handler Scanning
# -30: Stage 3 - Spatial Clustering
# -40: Stage 4 - Candidate Resolution & Culling
# -50: Stage 5 - Asset Capabilities & Orientation
# -60: Stage 6 - Instancing (reserved)

# Stage Snapshots (-X0) 'print_debug_json()' use
# Verbose Trace Logs (-X1) per-item 'debug_log()'


# =============================================================================
# DEBUG / DEVELOPER UTILITIES
# =============================================================================

def is_debug_enabled(debug: DebugLevel) -> bool:
	"""Returns True if debug output should run for the current `bpy.app.debug_value`."""
	if not MESHSWAP_ENABLE_DEBUG:
		return False
	if debug is None or isinstance(debug, bool):
		return bool(debug)
	if isinstance(debug, int):
		return debug == bpy.app.debug_value
	return bpy.app.debug_value in debug


def debug_log(debug: DebugLevel, msg: str, msg_prefix: str = "") -> None:
	"""
	Prints a debug message if the specified debugging condition is met.

	Args:
		debug: A debug level int, set/tuple of levels, or bool to enable/disable logging.
		msg: The primary debug message content to print.
		msg_prefix: An optional prefix string to display before the message.
	"""
	if is_debug_enabled(debug):
		print(f"{msg_prefix} {msg}" if msg_prefix else msg)


def print_debug_json(
	item,
	debug: DebugLevel = True,
	compact: bool = True,
	precision: int = 4,
	matrix_as_srt: bool = False,
) -> None:
	"""Recursively serializes internal meshswap data structures and prints them as formatted JSON.

	Args:
		item: The data structure (dataclass, dict, list, etc.) to print.
		debug: A debug level int, set/tuple of levels, or bool to enable/disable printing.
		compact: Whether to round numbers to the nearest `precision` decimal digits.
		precision: Number of decimal places to round floats and vector/matrix components.
		matrix_as_srt: If True, decomposes all matrices into human-readable transform channels.
	"""
	if not is_debug_enabled(debug):
		return

	if isinstance(item, type):
		raise TypeError("print_debug_json() expects an instance or container, not a class/type.")

	def safe_transform(obj, depth: int = 0) -> SerializableType:
		# Anti-recursion safeguard
		if depth > 25:
			return "<MAX_DEPTH_REACHED>"

		# Primitives & None
		if obj is None or isinstance(obj, (str, bool, int)):
			return obj
		if isinstance(obj, float):
			return round(obj, precision)

		# Enums
		if isinstance(obj, Enum):
			return obj.value

		# Blender Math Types (Vector, Matrix, Euler, etc.)
		if isinstance(obj, Matrix):
			if matrix_as_srt:
				try:
					result = {}
					rows = len(obj)
					cols = len(obj[0]) if rows > 0 else 0

					if rows == 4 and cols == 4:
						loc, rot, scale = obj.decompose()
						euler = rot.to_euler()
						result["location"] = [round(c, precision) for c in loc]
						result["rotation_euler"] = [round(c, precision) for c in euler]
						result["scale"] = [round(c, precision) for c in scale]
					elif rows == 3 and cols == 3:
						# 3x3 matrices contain rotation and scale, but omit location
						mat4 = obj.to_4x4()
						_, rot, scale = mat4.decompose()
						euler = rot.to_euler()
						result["rotation_euler"] = [round(c, precision) for c in euler]
						result["scale"] = [round(c, precision) for c in scale]
					else:
						# General fallback for other matrix dimensions
						mat4 = obj.to_4x4() if rows < 4 else obj
						loc, rot, scale = mat4.decompose()
						euler = rot.to_euler()
						if rows >= 4:
							result["location"] = [round(c, precision) for c in loc]
						result["rotation_euler"] = [round(c, precision) for c in euler]
						result["scale"] = [round(c, precision) for c in scale]
					return result
				except Exception:
					# Fallback to raw matrix representation if decomposition fails (e.g. singular/zero-scale matrix)
					processed_matrix = [[round(c, precision) for c in row] for row in obj]
					return str(processed_matrix) if compact else processed_matrix
			else:
				processed_matrix = [[round(c, precision) for c in row] for row in obj]
				return str(processed_matrix) if compact else processed_matrix

		if isinstance(obj, (Vector, Euler, mathutils.Quaternion, mathutils.Color)):
			processed_vector = [round(c, precision) for c in obj]
			return str(processed_vector) if compact else processed_vector

		# Dataclasses (Iterate via fields to avoid deepcopy crashes on Blender C-extensions)
		if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
			return {f.name: safe_transform(getattr(obj, f.name), depth + 1) for f in dataclasses.fields(obj)}

		# NamedTuples & Mappings (Dicts)
		if hasattr(obj, "_asdict") and callable(obj._asdict):
			return {str(k): safe_transform(v, depth + 1) for k, v in obj._asdict().items()}
		if isinstance(obj, dict):
			return {str(k): safe_transform(v, depth + 1) for k, v in obj.items()}

		# Iterables (Lists, Tuples, Sets converted to lists for JSON compliance)
		if isinstance(obj, (list, tuple, set)):
			processed_items = [safe_transform(i, depth + 1) for i in obj]
			return str(processed_items) if compact and isinstance(obj, tuple) else processed_items

		# Blender Datablocks (Object, Collection, etc.) -> Safe representation
		if hasattr(obj, "name"):
			return f"<{type(obj).__name__}: {obj.name}>"

		# Generic class objects with __dict__
		if hasattr(obj, "__dict__"):
			try:
				return {k: safe_transform(v, depth + 1) for k, v in vars(obj).items() if not k.startswith("_")}
			except TypeError:
				pass

		return str(obj)

	# Transform and JSON print
	print(json.dumps(safe_transform(item), indent=2))
