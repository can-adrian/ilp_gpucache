"""Shading bindings and path-pattern rules.

Pure Python, no Maya imports, so it can be unit tested outside Maya.
C++ port: ShaderBinding -> small struct, ShadingRule -> struct with a
std::regex compiled once, resolve() -> one pass at load time.
"""
import fnmatch
import re


class ShaderBinding(object):
    """What a group of prims is drawn with.

    kind == "color":    VP2 stock blinn with `color`.
    kind == "material": a Maya shading node (by name), drawn via
                        MShaderManager.getShaderFromNode, falling back to
                        blinn using `color` if that fails.
    """

    __slots__ = ("kind", "color", "material")

    def __init__(self, kind="color", color=(0.6, 0.6, 0.6), material=None):
        self.kind = kind
        self.color = tuple(float(c) for c in color)
        self.material = material

    def key(self):
        # Prims whose bindings share a key are batched into one render item.
        if self.kind == "material" and self.material:
            return ("material", self.material)
        return ("color",) + tuple(round(c, 4) for c in self.color)

    def __eq__(self, other):
        return isinstance(other, ShaderBinding) and self.key() == other.key()

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash(self.key())

    def __repr__(self):
        return "ShaderBinding(%r)" % (self.key(),)


def _compile(pattern):
    """Turn a user pattern into a regex matched against a full prim path.

    - "re:<regex>"  : raw regex, matched with re.search semantics anchored
                      by the user if they want.
    - glob          : "*" and "?" match across "/" too. A glob that does not
                      start with "/" may match at any depth (we prepend "*/").
    """
    pattern = pattern.strip()
    if pattern.startswith("re:"):
        return re.compile(pattern[3:])
    if not pattern.startswith("/") and not pattern.startswith("*"):
        pattern = "*/" + pattern
    return re.compile(fnmatch.translate(pattern))


class ShadingRule(object):
    __slots__ = ("pattern", "binding", "enabled", "_rx", "_is_regex")

    def __init__(self, pattern, binding, enabled=True):
        self.pattern = pattern
        self.binding = binding
        self.enabled = enabled
        self._is_regex = pattern.strip().startswith("re:")
        self._rx = _compile(pattern) if pattern.strip() else None

    def matches(self, path):
        """A rule matches a prim if it matches the prim path or any ancestor,
        so "/char/body_GRP" shades everything under that group."""
        if not self.enabled or self._rx is None:
            return False
        if self._is_regex:
            return self._rx.search(path) is not None
        p = path
        while p and p != "/":
            if self._rx.match(p):
                return True
            p = p.rsplit("/", 1)[0]
        return False


def resolve(paths, rules, default_binding):
    """Return {path: binding}. First enabled matching rule wins.

    Runs once per (paths, rules) change, never per frame.
    Cost is O(prims * rules * depth) regex matches, which is milliseconds
    for thousands of prims.
    """
    out = {}
    for path in paths:
        chosen = default_binding
        for rule in rules:
            if rule.matches(path):
                chosen = rule.binding
                break
        out[path] = chosen
    return out
