#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 The Meson Development Team

from __future__ import annotations
from contextvars import ContextVar
import itertools
import typing as T
from dataclasses import dataclass
from enum import Enum, IntEnum, IntFlag
from collections import defaultdict

from mesonbuild.hermetic.hermetic_platform import HermeticPlatformInstance
from mesonbuild.convert.common_defs import (
    CustomSelect,
    FlagScope,
    SelectId,
    SelectInstance,
    SelectKind,
    SelectPoint,
)
from mesonbuild.convert.instance.convert_instance_custom_target import ConvertInstanceCustomTarget
from mesonbuild.convert.instance.convert_instance_build_target import RustABI


class ConvertAttr(Enum):
    # Common attributes (1-100)
    INCLUDES = 1
    LDFLAGS = 2  # LinkOpts in Bazel
    NAME = 3
    OUT = 4
    PYTHON_MAIN = 5
    RUSTFLAGS = 6
    RUST_CRATE_NAME = 7
    RUST_CRATE_ROOT = 8
    RUST_EDITION = 9
    RUST_PROC_MACROS = 10
    SRCS = 11
    TOOLS = 12

    # Soong-specific attributes (101-200)
    SOONG_APEX_AVAILABLE = 101
    SOONG_BINDGEN_FLAGS = 102
    SOONG_CFLAGS = 103
    SOONG_CPPFLAGS = 104
    SOONG_CPP_STD = 105
    SOONG_C_STD = 106
    SOONG_DEFAULTS = 107
    SOONG_ENABLED = 108
    SOONG_EXPORT_GENERATED_HEADERS = 109
    SOONG_EXTRA_INCLUDE_DIR_DEPS = 110
    SOONG_GENERATED_HEADERS = 111
    SOONG_HANDLE_STATIC_INLINE = 112
    SOONG_HEADER_LIBS = 113
    SOONG_HOST_SUPPORTED = 114
    SOONG_LINKER_VERSION_SCRIPT = 115
    SOONG_PYTHON_LIBS = 116
    SOONG_RLIBS = 117
    SOONG_RUST_CFGS = 118
    SOONG_RUST_LIBS = 119
    SOONG_SHARED_LIBRARIES = 120
    SOONG_SOURCE_STEM = 121
    SOONG_STATIC_INLINE_LIBRARY = 122
    SOONG_STATIC_LIBRARIES = 123
    SOONG_STRICT_DEPS = 124
    SOONG_VENDOR = 125
    SOONG_VENDOR_AVAILABLE = 126
    SOONG_WHOLE_STATIC_LIBRARIES = 127
    SOONG_WRAPPER_SRC = 128

    # Bazel-specific attributes (201-300)
    BAZEL_DEPS = 201
    BAZEL_FLAGS = 202
    BAZEL_HDRS = 203


CURRENT_CONFIG: ContextVar[str] = ContextVar('convert_current_config', default='')


@dataclass(frozen=True)
class ConsolidationUniverse:
    seen_by_config: T.Dict[str, T.Set[SelectPoint]]
    custom_selects: T.Dict[SelectId, CustomSelect]


@dataclass
class SelectNode:
    select_ids: T.List[SelectId]
    select_tuples: T.List[T.Tuple[T.List[str], T.List[str]]]


_AXIS_ORDER = {SelectKind.OS: 0, SelectKind.ARCH: 1}


def _find_relevant_custom_axes(
    by_cfg: T.Dict[str, T.Set[SelectPoint]],
    seen_by_cfg: T.Dict[str, T.Set[SelectPoint]],
    custom_ids: T.Sequence[SelectId],
) -> T.Tuple[SelectId, ...]:
    """
    Finds custom axes (in custom_ids) that actually flip the value
    Parameters:
    - by_cfg: Map of config_name to SelectPoints where the value was present
    - seen_by_cfg: Map of config_name to ALL SelectPoints evaluated in that config
    - custom_ids: The set of all custom variable axes declared in the TOML
    """
    relevant: T.Set[SelectId] = set()
    for cfg, present in by_cfg.items():
        seen = seen_by_cfg.get(cfg, set()) | present
        for c_id in custom_ids:
            if c_id in relevant:
                continue
            groups: T.Dict[SelectPoint, T.Set[bool]] = defaultdict(set)
            for pt in seen:
                groups[frozenset(i for i in pt if i.select_id != c_id)].add(pt in present)
            if any(len(vals) > 1 for vals in groups.values()):
                relevant.add(c_id)
    return tuple(sorted(relevant))


def _build_truth_table(
    all_seen: T.Set[SelectPoint],
    all_present: T.Set[SelectPoint],
    axes: T.Tuple[SelectId, ...],
    n_base: int,
    custom_selects: T.Dict[SelectId, CustomSelect],
) -> T.Tuple[T.Set[T.Tuple[str, ...]], T.Set[T.Tuple[str, ...]]]:
    """
    Splits raw SelectPoints for one attribute value into two sets:
    * t_set (true set) - points where the value is present
    * f_set (false set) - points where the value is absent

    Parameters
    - all_seen: All SelectPoints evaluated across the whole run.
    - all_present: All SelectPoints where this attribute value appeared.
    - axes: Only the axes that matter for this value (irrelevant axes are already dropped).
    - n_base: Number of leading platform axes (2 for (ARCH, OS), 0 for Soong filegroup).
              pt[:n_base] is the platform (arch, os), and axes[n_base:] are the relevant
              custom axes.
    - custom_selects: CustomSelects from the TOML (used for default_value and possible_values).
    """
    def proj(pt: SelectPoint) -> T.Tuple[str, ...]:
        m = {i.select_id: i.value for i in pt}
        return tuple(
            m.get(ax, custom_selects[ax].default_value if ax in custom_selects else 'default')
            for ax in axes
        )

    t_set = {proj(pt) for pt in all_present}
    u_set = {proj(pt) for pt in all_seen} | t_set

    # The loop is to expand platforms that never varied a custom variable
    # Example:
    # Source file 'platform_android.c' (from '138 hermetic basic'):
    # * android_cfg: ran with `platforms: {"default", "none"}`:
    #   file is present on "default", absent on "none".
    # * linux_cfg: only ever ran with platforms = "default": file is [always] present.
    #
    # Without the loop:
    # t_set = { ("arm64", "android", "default"),
    #           ("x86_64", "android", "default"),
    #           ("x86_64", "linux_glibc", "default") }
    # f_set = { ("arm64", "android", "none"),
    #           ("x86_64", "android", "none") }
    #
    # With the expansion loop:
    # Because Linux only ever saw platforms == {"default"}, the loop copies Linux's result
    # across all values of platforms:
    # t_set = { ("arm64", "android", "default"),
    #           ("x86_64", "android", "default"),
    #           ("x86_64", "linux_glibc", "default"),
    #           ("x86_64", "linux_glibc", "none") }
    # f_set = { ("arm64", "android", "none"),
    #           ("x86_64", "android", "none") }
    for idx in range(n_base, len(axes)):
        cs = custom_selects[axes[idx]]
        by_plat: T.Dict[T.Tuple[str, ...], T.Set[str]] = defaultdict(set)
        for pt in u_set:
            by_plat[pt[:n_base]].add(pt[idx])
        for pt in list(u_set):
            if by_plat[pt[:n_base]] == {cs.default_value}:
                for val in cs.possible_values:
                    exp = pt[:idx] + (val,) + pt[idx + 1:]
                    u_set.add(exp)
                    if pt in t_set:
                        t_set.add(exp)
    return t_set, u_set - t_set


def _find_best_select(
    t_set: T.Set[T.Tuple[str, ...]],
    f_set: T.Set[T.Tuple[str, ...]],
    axes: T.Tuple[SelectId, ...],
) -> T.Tuple[bool, T.Tuple[SelectId, ...], T.Tuple[T.Tuple[str, ...], ...]]:
    """
    Searches for the simplest single `select()` that cleanly separates t_set (present) from
    f_set (absent).
    Parameters:
      - t_set, f_set: value tuples from _build_truth_table
      - axes: their column headers, e.g. (ARCH, OS, platforms)

    Returns:
     - is_neg:  false - positive select (arms get [val], default gets []);
                true - negative select (arms get [], default gets [val]).
     - sub_axes: the subset of axes needed in select().
     - arms: sorted non-default branch keys to emit.
    """
    best: T.Optional[T.Tuple[bool, T.Tuple[SelectId, ...], T.Tuple[T.Tuple[str, ...], ...]]] = None
    best_cost: T.Optional[T.Tuple[int, int, int, T.Tuple[int, ...]]] = None
    n = len(axes)
    for r in range(1, n + 1):
        for idxs in itertools.combinations(range(n), r):
            t_proj = {tuple(pt[i] for i in idxs) for pt in t_set}
            f_proj = {tuple(pt[i] for i in idxs) for pt in f_set}
            if not t_proj.isdisjoint(f_proj):
                continue
            sub_axes = tuple(axes[i] for i in idxs)
            axis_order = tuple(_AXIS_ORDER.get(a.select_kind, 2) for a in sub_axes)
            for is_neg, proj in ((False, t_proj), (True, f_proj)):
                if ('default',) * r in proj:
                    continue
                cost = (len(proj), int(is_neg), r, axis_order)
                if best_cost is None or cost < best_cost:
                    best_cost = cost
                    best = (is_neg, sub_axes, tuple(sorted(proj)))
    assert best is not None
    return best


class ConvertAttrNode:
    """Representation of target attributes.

    For example:

       inc = include_directories('common')
       srcs = files('common.c');
       if host_machine.system() == 'linux':
          inc += include_directories('linux')
          srcs += files('linux.c')
       elif host_machine.system == 'windows'
          inc += include_directories('windows')
          srcs += files('windows.c')

    If a build target uses both 'inc' and 'srcs', then it would
    have the 'inc'/'srcs' attributes.  These attributes would
    have a set of common values and conditional values.

    The conditionality is provided the platform-generated SelectInstances
    as well as the user-provided SelectInstances.
    """

    def __init__(self, attribute: ConvertAttr, no_sort: bool):
        self.attribute = attribute
        # When no_sort is True, preserve insertion order and duplicates using a list
        # instead of a sorted set.
        if no_sort:
            self.common_values: T.Union[T.List[str], T.Set[str]] = []
        else:
            self.common_values = set()
        self.value_points_by_config: T.Dict[str, T.Dict[str, T.Set[SelectPoint]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self.select_nodes: T.List[SelectNode] = []

    def add_common_values(self, values: T.List[str]) -> None:
        if isinstance(self.common_values, list):
            if not self.common_values:
                self.common_values.extend(values)
        else:
            self.common_values.update(values)

    def add_conditional_values(self, label: T.Set[SelectInstance],
                               values: T.List[str]) -> None:  # fmt: skip
        cfg = CURRENT_CONFIG.get()
        point = frozenset(label)
        for value in values:
            self.value_points_by_config[value][cfg].add(point)

    def consolidate_conditionals(self, universe: ConsolidationUniverse) -> None:
        """
        Runs on each attribute (e.g. `srcs`, `cflags`, etc) and simplifies raw data into the
        minimal build file representation:
        - If value is present across ALL configurations (e.g. every evaluated arch/os/custom_var
          combination) then mark it as common_value.
        - Otherwise - group values into SelectNode for Soong/Bazel (`select(...)` blocks).
        """
        self.select_nodes = []
        if not self.value_points_by_config:
            return

        # Set of all dimensions that appeared on any label added to this attribute node.
        # Example #1:
        #   cc_library srcs: {ARCH, OS, test_proj:perfetto, test_proj:platforms}
        # Example #2:
        #   filegroup srcs: {test_proj:perfetto, test_proj:platforms} (notice no OS/Arch)
        node_axes = {
            inst.select_id
            for by_cfg in self.value_points_by_config.values()
            for pts in by_cfg.values()
            for pt in pts
            for inst in pt
        }

        # Non-custom platform axes (Arch, OS) from node_axes
        # cc_library: (ARCH, OS)
        # filegroup: ()
        base_axes = tuple(
            sorted(ax for ax in node_axes if ax.select_kind in {SelectKind.ARCH, SelectKind.OS})
        )

        # Set of SelectKinds this attribute can actually select on (base_axes + CUSTOM)
        # cc_library: {ARCH, OS, CUSTOM}
        # filegroup: {CUSTOM}
        allowed_kinds = {ax.select_kind for ax in base_axes} | {SelectKind.CUSTOM}

        # Map of config_name to every SelectPoint (frozen set of arch/os/custom1/custom2/...)
        # evaluated during the whole run, stripped down to 'allowed_kinds'
        # cc_library:
        #  'android_cfg': { {arm64, android, custom1=default, custom2=valueX},
        #                   {arm64, android, custom1=valY, custom2=valueX}, ... },
        #  'linux_cfg': {...}
        # filegroup:
        #  strips ARCH/OS out of the recorded points so they match the CUSTOM-only points
        #  stored in the filegroup's value_points_by_config
        seen_by_cfg = {
            cfg: {
                frozenset(i for i in pt if i.select_id.select_kind in allowed_kinds) for pt in pts
            }
            for cfg, pts in universe.seen_by_config.items()
        }

        # Flat union of all points across all configs in seen_by_cfg
        # The full set of evaluated points used by _build_truth_table() to compute where a value
        # was absent
        all_seen = {pt for pts in seen_by_cfg.values() for pt in pts}

        # All custom variable SelectIds declared in the TOML ([[custom_variable]])
        # e.g. (test_proj:perfetto, test_proj:platforms)
        custom_ids = tuple(sorted(universe.custom_selects))

        # Positive select() blocks (match: [vals], default: [])
        # if 'a.c' is on ("android",) and 'b.c' is on ("linux_glibc",), both have sids = (OS,)
        # pos_nodes[(OS,)] = { ("android",): ["a.c"], ("linux_glibc",): ["b.c"] }
        # Emits: select(os(), { "android": ["a.c"], "linux_glibc": ["b.c"], default: [] })
        pos_nodes: T.Dict[T.Tuple[SelectId, ...], T.Dict[T.Tuple[str, ...], T.List[str]]] = (
            defaultdict(lambda: defaultdict(list))
        )

        # Negative select() blocks
        # if platform_android.c and foo.c are both excluded only on ("android", "none"):
        # neg_nodes[((OS, platforms), (("android", "none"),))] = ["platform_android.c", "foo.c"]
        # Emits: select((os(), platforms), {
        #            ("android", "none"): [],
        #            (default, default): ["foo.c", "platform_android.c"],
        #        })
        neg_nodes: T.Dict[
            T.Tuple[T.Tuple[SelectId, ...], T.Tuple[T.Tuple[str, ...], ...]], T.List[str]
        ] = defaultdict(list)

        for value, by_cfg in self.value_points_by_config.items():
            if value in self.common_values:
                continue
            axes = base_axes + _find_relevant_custom_axes(by_cfg, seen_by_cfg, custom_ids)
            all_present = {pt for pts in by_cfg.values() for pt in pts}
            t_set, f_set = _build_truth_table(
                all_seen, all_present, axes, len(base_axes), universe.custom_selects
            )
            if not f_set:
                if isinstance(self.common_values, list):
                    if value not in self.common_values:
                        self.common_values.append(value)
                else:
                    self.common_values.add(value)
                continue

            is_neg, sids, arms = _find_best_select(t_set, f_set, axes)
            if is_neg:
                neg_nodes[(sids, arms)].append(value)
            else:
                for vals in arms:
                    pos_nodes[sids][vals].append(value)

        for sids in sorted(pos_nodes):
            tuples_map = pos_nodes[sids]
            select_tuples = [
                (list(vals), sorted(attr_vals))
                for vals, attr_vals in sorted(
                    tuples_map.items(), key=lambda kv: (kv[0].count('default'), kv[0])
                )
            ]
            select_tuples.append((['default'] * len(sids), []))
            self.select_nodes.append(SelectNode(list(sids), select_tuples))

        for sids, excluded in sorted(neg_nodes):
            select_tuples = [
                (list(ex), []) for ex in sorted(excluded, key=lambda x: (x.count('default'), x))
            ]
            select_tuples.append((['default'] * len(sids), sorted(neg_nodes[(sids, excluded)])))
            self.select_nodes.append(SelectNode(list(sids), select_tuples))

    def get_select_nodes(self) -> T.List[SelectNode]:
        return self.select_nodes

    def empty(self) -> bool:
        return bool(not self.common_values and not self.select_nodes)


# Determines the order in which ConvertTargets are emitted
class ConvertTargetType(IntEnum):
    FILEGROUP = 0
    PYTHON_BINARY = 1
    PYTHON_LIBRARY = 2
    CUSTOM_TARGET = 3
    CC_CUSTOM_TARGET = 4
    INCLUDE_DIRECTORY = 5
    FLAG = 6
    RUST_FLAG = 7
    STATIC_LIBRARY = 8
    SHARED_LIBRARY = 9
    EXECUTABLE = 10
    RUST_BINDGEN = 11
    RUST_PROC_MACRO = 12
    RUST_STATIC = 13
    RUST_DYNAMIC = 14
    RUST_EXECUTABLE = 15
    RUST_FFI_STATIC = 16
    RUST_FFI_SHARED = 17
    UNKNOWN = 18


class SoongTargetBlock(IntFlag):
    NONE = 0
    HOST_MULTILIB = 1
    ANDROID_MULTILIB = 2
    ANDROID_32_BIT = 4
    ANDROID_INSTALL = 8

    def has(self, flag: SoongTargetBlock) -> bool:
        return bool(self.value & flag.value)


class ConvertTarget:
    """Base class for all converted build targets"""

    def __init__(self, name: str, subdir: str):
        self.name = name
        self.subdir = subdir
        self.single_attributes: T.Dict[ConvertAttr, str] = {}
        self.attribute_nodes: T.Dict[ConvertAttr, ConvertAttrNode] = {}
        self.single_attributes[ConvertAttr.NAME] = f'"{name}"'
        self.target_type = ConvertTargetType.UNKNOWN
        self.soong_target_block: SoongTargetBlock = SoongTargetBlock.NONE
        self.platforms: T.Set[HermeticPlatformInstance] = set()
        self.flags: T.Dict[str, ConvertFlag] = {}

    def get_attribute_node(self, attribute: ConvertAttr,
                           no_sort: bool = False) -> ConvertAttrNode:  # fmt: skip
        if attribute not in self.attribute_nodes:
            self.attribute_nodes[attribute] = ConvertAttrNode(attribute, no_sort=no_sort)

        return self.attribute_nodes[attribute]

    def is_active_for_label(self, attribute: ConvertAttr,
                            label: T.Set[SelectInstance]) -> bool:  # fmt: skip
        """Checks if a target has any values defined for the specific label."""
        attr_node = self.attribute_nodes.get(attribute)
        if not attr_node:
            return False

        # If it has common values, it's active for all labels
        if attr_node.common_values:
            return True

        # Check if the exact current label was used to add values
        point = frozenset(label)
        for by_cfg in attr_node.value_points_by_config.values():
            if any(point in pts for pts in by_cfg.values()):
                return True
        return False

    def finish(self, universe: ConsolidationUniverse) -> None:
        for node in self.attribute_nodes.values():
            node.consolidate_conditionals(universe)

    def __lt__(self, other: ConvertTarget) -> bool:
        if self.target_type is not other.target_type:
            return self.target_type < other.target_type
        return self.name < other.name

    def emit(self) -> str:
        return ''


class ConvertFileGroup(ConvertTarget):
    def __init__(self, name: str, subdir: str):
        super().__init__(name, subdir)
        self.target_type = ConvertTargetType.FILEGROUP


class ConvertPythonBinary(ConvertTarget):
    def __init__(self, name: str, subdir: str):
        super().__init__(name, subdir)
        self.target_type = ConvertTargetType.PYTHON_BINARY


class ConvertCustomTarget(ConvertTarget):
    def __init__(self, name: str, subdir: str,
                 custom_target_instance: ConvertInstanceCustomTarget,
                 arch_variant: bool = False):  # fmt: skip
        super().__init__(name, subdir)
        self.cmd: str = ''
        self.instance = custom_target_instance
        self.target_type = (
            ConvertTargetType.CC_CUSTOM_TARGET if arch_variant else ConvertTargetType.CUSTOM_TARGET
        )


class ConvertFlag(ConvertTarget):
    def __init__(self, name: str, subdir: str, language: str, scope: FlagScope):
        super().__init__(name, subdir)
        self.language = language
        self.scope = scope
        if language == 'rust':
            self.target_type = ConvertTargetType.RUST_FLAG
        else:
            self.target_type = ConvertTargetType.FLAG


class ConvertIncludeDirectory(ConvertTarget):
    def __init__(self, name: str, subdir: str):
        super().__init__(name, subdir)
        self.target_type = ConvertTargetType.INCLUDE_DIRECTORY


class ConvertBuildTarget(ConvertTarget):
    def __init__(self, name: str, subdir: str, rust_abi: RustABI):
        super().__init__(name, subdir)
        self.rust_abi = rust_abi


class ConvertStaticLibrary(ConvertBuildTarget):
    def __init__(self, name: str, subdir: str, rust_abi: RustABI):
        super().__init__(name, subdir, rust_abi)
        if rust_abi is RustABI.RUST_STATIC:
            self.target_type = ConvertTargetType.RUST_STATIC
        elif rust_abi is RustABI.C:
            self.target_type = ConvertTargetType.RUST_FFI_STATIC
        else:
            self.target_type = ConvertTargetType.STATIC_LIBRARY


class ConvertSharedLibrary(ConvertBuildTarget):
    def __init__(self, name: str, subdir: str, rust_abi: RustABI):
        super().__init__(name, subdir, rust_abi)
        if rust_abi is RustABI.RUST_DYNAMIC:
            self.target_type = ConvertTargetType.RUST_DYNAMIC
        elif rust_abi is RustABI.C:
            self.target_type = ConvertTargetType.RUST_FFI_SHARED
        elif rust_abi is RustABI.PROC_MACRO:
            self.target_type = ConvertTargetType.RUST_PROC_MACRO
        else:
            self.target_type = ConvertTargetType.SHARED_LIBRARY


class ConvertExecutable(ConvertBuildTarget):
    def __init__(self, name: str, subdir: str, rust_abi: RustABI):
        super().__init__(name, subdir, rust_abi)
        if rust_abi is RustABI.BINARY:
            self.target_type = ConvertTargetType.RUST_EXECUTABLE
        else:
            self.target_type = ConvertTargetType.EXECUTABLE


class ConvertRustBindgen(ConvertTarget):
    def __init__(self, name: str, subdir: str):
        super().__init__(name, subdir)
        self.target_type = ConvertTargetType.RUST_BINDGEN
