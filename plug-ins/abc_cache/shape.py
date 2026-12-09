"""abcCacheShape: the DAG shape node.

C++ port: MPxSurfaceShape subclass with the same static MObject attributes.
The node owns the CacheScene (reader + shader groups); the VP2 override
only reads from it.

Frame model
  inputFrame = frame            if useFrameInput
             = time (in frames) otherwise (time is connected to time1)
  cacheFrame = inputFrame * speed + frameOffset, then cycleMode is applied
  outFrame   = cacheFrame (output attr, so you can see / reuse it)
`frame` is a plain keyable double: key it, drive it with an expression or
connect anything to it (retimes, holds, per-instance offsets).
"""
import maya.api.OpenMaya as om
import maya.api.OpenMayaRender as omr

from . import reader as abc_reader
from .geometry import CYCLE_HOLD, CYCLE_LOOP, CYCLE_PINGPONG, CacheScene, apply_cycle
from .shading import ShaderBinding, ShadingRule

TYPE_NAME = "abcCacheShape"
# Local dev ID range (0x00000-0x7ffff). Get a registered block from Autodesk
# before shipping, or IDs can collide with other studios' plugins.
TYPE_ID = om.MTypeId(0x0007F7A1)
DRAW_CLASSIFICATION = "drawdb/subscene/abcCacheShape"
DRAW_REGISTRANT = "abcCacheShapeOverride"

BACKENDS = ["auto", "alembic", "usd"]


def seconds_per_frame():
    return om.MTime(1.0, om.MTime.uiUnit()).asUnits(om.MTime.kSeconds)


class AbcCacheShape(om.MPxSurfaceShape):
    # attribute MObjects, filled by initialize()
    aFileName = None
    aBackend = None
    aTime = None
    aUseFrameInput = None
    aFrame = None
    aSpeed = None
    aFrameOffset = None
    aCycleMode = None
    aOutFrame = None
    aDefaultColor = None
    aDefaultShader = None
    aRules = None
    aRulePattern = None
    aRuleColor = None
    aRuleShader = None
    aRuleEnabled = None

    _frame_inputs = ()
    _shading_inputs = ()

    @classmethod
    def creator(cls):
        return cls()

    @classmethod
    def initialize(cls):
        tAttr = om.MFnTypedAttribute()
        nAttr = om.MFnNumericAttribute()
        uAttr = om.MFnUnitAttribute()
        eAttr = om.MFnEnumAttribute()
        mAttr = om.MFnMessageAttribute()
        cAttr = om.MFnCompoundAttribute()

        cls.aFileName = tAttr.create("cacheFileName", "cfn", om.MFnData.kString)
        tAttr.usedAsFilename = True

        cls.aBackend = eAttr.create("readerBackend", "rbk", 0)
        for i, name in enumerate(BACKENDS):
            eAttr.addField(name, i)

        cls.aTime = uAttr.create("time", "tm", om.MFnUnitAttribute.kTime, 0.0)
        uAttr.keyable = False

        cls.aUseFrameInput = nAttr.create("useFrameInput", "ufi", om.MFnNumericData.kBoolean, False)
        nAttr.keyable = True
        cls.aFrame = nAttr.create("frame", "frm", om.MFnNumericData.kDouble, 1.0)
        nAttr.keyable = True
        cls.aSpeed = nAttr.create("speed", "spd", om.MFnNumericData.kDouble, 1.0)
        nAttr.keyable = True
        cls.aFrameOffset = nAttr.create("frameOffset", "fof", om.MFnNumericData.kDouble, 0.0)
        nAttr.keyable = True

        cls.aCycleMode = eAttr.create("cycleMode", "cym", CYCLE_HOLD)
        eAttr.addField("hold", CYCLE_HOLD)
        eAttr.addField("loop", CYCLE_LOOP)
        eAttr.addField("pingPong", CYCLE_PINGPONG)
        eAttr.keyable = True

        cls.aOutFrame = nAttr.create("outFrame", "ofr", om.MFnNumericData.kDouble, 0.0)
        nAttr.writable = False
        nAttr.storable = False

        cls.aDefaultColor = nAttr.createColor("defaultColor", "dcl")
        nAttr.default = (0.6, 0.6, 0.6)
        nAttr.keyable = True
        cls.aDefaultShader = mAttr.create("defaultShader", "dsh")

        cls.aRulePattern = tAttr.create("rulePattern", "rpt", om.MFnData.kString)
        cls.aRuleColor = nAttr.createColor("ruleColor", "rcl")
        nAttr.default = (0.8, 0.3, 0.3)
        cls.aRuleShader = mAttr.create("ruleShader", "rsh")
        cls.aRuleEnabled = nAttr.create("ruleEnabled", "ren", om.MFnNumericData.kBoolean, True)
        cls.aRules = cAttr.create("shadingRules", "srl")
        for child in (cls.aRulePattern, cls.aRuleColor, cls.aRuleShader, cls.aRuleEnabled):
            cAttr.addChild(child)
        cAttr.array = True
        cAttr.usesArrayDataBuilder = True

        for a in (cls.aFileName, cls.aBackend, cls.aTime, cls.aUseFrameInput, cls.aFrame,
                  cls.aSpeed, cls.aFrameOffset, cls.aCycleMode, cls.aOutFrame,
                  cls.aDefaultColor, cls.aDefaultShader, cls.aRules):
            cls.addAttribute(a)

        cls._frame_inputs = (cls.aFileName, cls.aBackend, cls.aTime, cls.aUseFrameInput,
                             cls.aFrame, cls.aSpeed, cls.aFrameOffset, cls.aCycleMode)
        for a in cls._frame_inputs:
            cls.attributeAffects(a, cls.aOutFrame)
        cls._shading_inputs = (cls.aDefaultColor, cls.aDefaultShader, cls.aRules,
                               cls.aRulePattern, cls.aRuleColor, cls.aRuleShader, cls.aRuleEnabled)

    # ------------------------------------------------------------------
    def __init__(self):
        om.MPxSurfaceShape.__init__(self)
        self.scene = None
        self.load_error = None
        self._file_sig = None
        self._shade_sig = None
        self.groups_version = 0     # bumps when prim->group membership changes
        self.shading_version = 0    # bumps when any binding changes

    def postConstructor(self):
        self.isRenderable = True

    # -- scene loading ---------------------------------------------------
    def _ensure_scene(self):
        node = self.thisMObject()
        fn = om.MFnDependencyNode(node)
        path = fn.findPlug(self.aFileName, False).asString()
        backend = BACKENDS[fn.findPlug(self.aBackend, False).asInt()]
        sig = (path, backend)
        if sig != self._file_sig:
            self._file_sig = sig
            self._shade_sig = None
            self.scene, self.load_error = None, None
            if path:
                try:
                    self.scene = CacheScene(abc_reader.open_cache(path, backend))
                except Exception as e:
                    self.load_error = str(e)
                    om.MGlobal.displayError("%s: %s" % (fn.name(), e))
        if self.scene is not None:
            self._ensure_groups(fn)
        return self.scene

    def _read_binding(self, color_plug, shader_plug):
        color = tuple(color_plug.child(i).asFloat() for i in range(3))
        src = shader_plug.source()
        if not src.isNull:
            name = om.MFnDependencyNode(src.node()).name()
            return ShaderBinding("material", color, name)
        return ShaderBinding("color", color)

    def read_rules(self, fn=None):
        fn = fn or om.MFnDependencyNode(self.thisMObject())
        default = self._read_binding(fn.findPlug(self.aDefaultColor, False),
                                     fn.findPlug(self.aDefaultShader, False))
        rules = []
        arr = fn.findPlug(self.aRules, False)
        for i in range(arr.numElements()):
            el = arr.elementByPhysicalIndex(i)
            pattern = el.child(self.aRulePattern).asString()
            if not pattern.strip():
                continue
            binding = self._read_binding(el.child(self.aRuleColor), el.child(self.aRuleShader))
            rules.append(ShadingRule(pattern, binding, el.child(self.aRuleEnabled).asBool()))
        return rules, default

    def _ensure_groups(self, fn):
        rules, default = self.read_rules(fn)
        sig = (default.key(), tuple((r.pattern, r.enabled, r.binding.key()) for r in rules))
        if sig == self._shade_sig:
            return
        self._shade_sig = sig
        before = [tuple(p.path for p in g.prims) for g in self.scene.groups]
        self.scene.regroup(rules, default)
        after = [tuple(p.path for p in g.prims) for g in self.scene.groups]
        if before != after:
            self.groups_version += 1
        self.shading_version += 1

    # -- frame -----------------------------------------------------------
    def compute(self, plug, data):
        if plug != self.aOutFrame:
            return None
        if data.inputValue(self.aUseFrameInput).asBool():
            frame = data.inputValue(self.aFrame).asDouble()
        else:
            frame = data.inputValue(self.aTime).asTime().asUnits(om.MTime.uiUnit())
        frame = frame * data.inputValue(self.aSpeed).asDouble() + data.inputValue(self.aFrameOffset).asDouble()
        mode = data.inputValue(self.aCycleMode).asShort()
        scene = self._ensure_scene()
        if scene is not None and mode != CYCLE_HOLD:
            spf = seconds_per_frame()
            frame = apply_cycle(frame, scene.start_sec / spf, scene.end_sec / spf, mode)
        out = data.outputValue(self.aOutFrame)
        out.setDouble(frame)
        data.setClean(plug)

    def cache_seconds(self):
        """Pull outFrame (triggers compute) and convert to cache seconds."""
        frame = om.MPlug(self.thisMObject(), self.aOutFrame).asDouble()
        return frame * seconds_per_frame()

    # -- dirty propagation to VP2 ------------------------------------------
    def _mark_draw_dirty(self):
        omr.MRenderer.setGeometryDrawDirty(self.thisMObject(), True)

    def setDependentsDirty(self, plug, plugArray):
        # DG mode. Any input change -> ask VP2 to call our override again.
        attr = plug.attribute()
        if attr in self._frame_inputs or attr in self._shading_inputs:
            self._mark_draw_dirty()

    def preEvaluation(self, context, evaluationNode):
        # Evaluation Manager mode (setDependentsDirty is not called there).
        if context.isNormal():
            for a in self._frame_inputs + self._shading_inputs:
                if evaluationNode.dirtyPlugExists(a):
                    self._mark_draw_dirty()
                    break

    # -- bounds ------------------------------------------------------------
    def isBounded(self):
        return True

    def boundingBox(self):
        scene = self._ensure_scene()
        if scene is not None:
            b = scene.bounds(self.cache_seconds())
            if b is not None:
                lo, hi = b
                return om.MBoundingBox(om.MPoint(*map(float, lo)), om.MPoint(*map(float, hi)))
        return om.MBoundingBox(om.MPoint(-0.5, -0.5, -0.5), om.MPoint(0.5, 0.5, 0.5))

    # -- draw-facing API used by the override -------------------------------
    def draw_state(self):
        """(scene, cache_seconds). Loads/regroups lazily."""
        scene = self._ensure_scene()
        if scene is None:
            return None, 0.0
        return scene, self.cache_seconds()
