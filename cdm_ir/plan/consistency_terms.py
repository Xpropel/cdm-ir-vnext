"""Word lists behind ``plan.consistency_scan`` and where each one comes from.

None of them names this project: what a plan is about (its use, storeys, location)
is read from the plan's own overview chapter; these lists only say which words
carry such a fact.

* Parameter names: process parameters GB 50666-2011 (混凝土结构工程施工规范),
  GB 50204-2015 and JGJ/T 104-2011 (建筑工程冬期施工规程) set limits on, in the
  forms plans write them. A parameter is a stage or aspect plus a head word:
  出罐温度 and 入模温度 are different parameters, and a bare 温度 / 时间 / 厚度 /
  间距 is never read as one.
* Members and materials name the object a value belongs to; conditions (冬期,
  大体积, 抗震 …) name the case it applies to. Two values are compared only
  when both name the same objects under the same conditions. Member families:
  GB 50007-2011 (建筑地基基础设计规范) ch. 8 treats 条形基础, 筏形基础 and
  桩基承台 as kinds of 基础; 框架柱, 圈梁, 剪力墙 … are kinds of 柱, 梁, 墙 by
  name. The specific member wins when both are named.
* Units of physical quantities: GB 3100-1993 dimensions (torque N·m, stress MPa =
  N/mm²); only quantities whose unit has a single dimension are listed.
* Material lists: bar grades of GB 1499.1/1499.2 with the old class names (Ⅰ级 …),
  electrodes of GB/T 5117, admixture kinds of GB 8076.
* Grades in two systems: mechanical joints are Ⅰ、Ⅱ、Ⅲ级 since JGJ 107-2010 and were
  A、B、C级 in JGJ 107-2003; bars are named by grade (HPB300) in GB 1499.1/1499.2 and by
  class (Ⅰ级钢筋) before; concrete, mortar and cement take a 强度等级 (C30, M7.5, 42.5,
  GB 175 for cement) where they took a 标号 (300号, 75号, 425号); impermeability is P8
  where it was S8 (抗渗标号); structural steel is Q235/Q345 (GB/T 700, GB/T 1591) where
  it was A3/16Mn.
* Use words: only words a plan uses for the building it builds. The dwelling
  unit 户 belongs to residential buildings (GB 50096 住宅设计规范 counts 套/户:
  每户, 分户, 户型), 校内/校园 to schools, 病房 to hospitals. People words
  (住户, 学生, 师生, 患者) also describe neighbours and passers-by, and 户内/入户
  are electrical and piping terms, so none of them is listed. An attributive
  that places the word around the site (周边住户, 过往师生, 已建高层, 东侧为…)
  describes the surroundings, not this building.
* Place names: the provinces and prefecture-level cities of GB/T 2260 with their
  province. Names that are also everyday words or common substrings
  (保定 in 确保定期, 天水 in 雨天水泥, 广安 in 推广安全, 固原 in 加固原有 …) are
  left out; a few are kept with guards (大连 but not 加大连接, 南通 but not
  东南通道). A direction at the edge of a name may belong to a locative word
  instead: 河南侧 is 河 + 南侧, 湖南岸 is 湖 + 南岸, 以西安全 is 以西 + 安全; an
  administrative suffix (西安市, 河南省) settles it as a place. A place followed
  by a company or supplier word (…公司, …集团, …供应商) says where a firm is
  from, not where the project is, and is skipped.
"""

from __future__ import annotations

import re
from typing import NamedTuple


# (parameter, dimension, surface forms). Dimension picks the units a value may carry.
QUANTITIES: tuple[tuple[str, str, str], ...] = (
    ("出罐温度", "temperature", r"出罐(?:时的?)?温度"),
    ("出机温度", "temperature", r"出机(?:时的?)?温度"),
    ("入模温度", "temperature", r"入模(?:时的?)?温度"),
    ("入泵温度", "temperature", r"入泵温度"),
    ("浇筑温度", "temperature", r"浇[筑灌]温度"),
    ("拌合物温度", "temperature", r"拌[合和]物的?温度"),
    ("养护温度", "temperature", r"养护温度"),
    ("环境温度", "temperature", r"环境温度"),
    ("水温", "temperature", r"水温|水的(?:加热)?温度|水加热温度"),
    ("骨料温度", "temperature", r"骨料(?:加热)?温度"),
    ("内外温差", "temperature", r"内外温差"),
    ("里表温差", "temperature", r"里表温差"),
    ("搅拌时间", "time", r"搅拌的?时间|拌[合和]时间"),
    ("振捣时间", "time", r"振捣的?时间|振动时间"),
    ("养护时间", "time", r"(?:浇水|保湿|湿润)?养护的?时间|养护期"),
    ("间歇时间", "time", r"间歇的?时间|间隔时间"),
    ("停歇时间", "time", r"停歇时间"),
    ("中断时间", "time", r"中断时间"),
    ("运输时间", "time", r"运输时间"),
    ("延续时间", "time", r"延续时间|持续时间"),
    ("初凝时间", "time", r"初凝时间"),
    ("终凝时间", "time", r"终凝时间"),
    ("凝结时间", "time", r"凝结时间"),
    ("拆模时间", "time", r"拆模时间"),
    ("静停时间", "time", r"静停时间"),
    ("恒温时间", "time", r"恒温时间"),
    ("分层厚度", "length", r"分层(?:浇筑)?厚度|每一?层(?:浇筑)?的?厚度|浇筑层厚度"),
    ("虚铺厚度", "length", r"虚铺厚度"),
    ("保护层厚度", "length", r"保护层的?厚度"),
    ("自由下落高度", "length", r"(?:自由)?(?:下落|倾落)高度|卸料高度"),
    ("搭接长度", "length", r"搭接的?长度"),
    ("锚固长度", "length", r"锚固的?长度"),
    ("平直段长度", "length", r"平直(?:部分|段)?的?长度"),
    ("插入深度", "length", r"插入的?深度"),
    ("坍落度", "length", r"[坍塌]落度"),
    ("扩展度", "length", r"扩展度"),
    ("最大粒径", "length", r"最大粒径"),
    ("粒径", "length", r"(?<!最大)粒径"),
    ("焊包高度", "length", r"焊包高度"),
    # GB 50204-2015 5.3 bends and hooks (90°, 135°), JGJ 18-2012 the bend at a welded joint.
    # A bare 弯折 / 弯钩 is the angle only right before its bound (弯折不大于3度).
    (
        "弯折角度", "angle",
        r"弯折的?角度?|弯曲角度|弯钩的?角度"
        r"|(?:弯折|弯钩)(?=\s*(?:不[应宜得能]?)?(?:大于|小于|超过|≤|<|≥|>|(?:应|宜)?为)\s*\d)",
    ),
    ("砂率", "percent", r"砂率"),
    ("含泥量", "percent", r"含泥量"),
    ("泥块含量", "percent", r"泥块含量"),
    ("含气量", "percent", r"含气量"),
    ("冷拉率", "percent", r"冷拉率"),
    ("见证取样比例", "percent", r"见证(?:取样)?(?:率|比例)"),
    ("接头面积百分率", "percent", r"接头(?:面积)?百分率"),
    ("掺量", "percent", r"掺量"),
    ("水胶比", "ratio", r"水胶比"),
    ("水灰比", "ratio", r"水灰比"),
    ("临界强度", "pressure", r"(?:抗冻|受冻|防冻)?临界强度"),
    ("强度等级", "grade", r"强度等级"),
    ("抗渗等级", "grade", r"抗渗等级"),
    ("人数", "count", r"(?:每班|作业|施工)?人数"),
)
# 间距 is a parameter only with what is spaced in front of it.
SPACING_SUBJECTS = (
    "箍筋", "钢筋", "主筋", "分布筋", "拉筋", "马凳", "马镫", "垫块", "立杆",
    "插点", "接头", "梯子筋", "测温点", "对拉螺栓", "穿墙螺栓", "移动",
)
SPACING_PATTERN = rf"(?P<subject>{'|'.join(SPACING_SUBJECTS)})的?间距"

UNITS: dict[str, dict[str, float]] = {
    "temperature": {"°C": 1.0, "°": 1.0, "度": 1.0},
    "time": {
        "s": 1.0, "秒": 1.0, "min": 60.0, "分钟": 60.0, "h": 3600.0, "小时": 3600.0,
        "d": 86400.0, "天": 86400.0, "昼夜": 86400.0,
    },
    "length": {"mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0},
    "percent": {"%": 1.0},
    "pressure": {"MPa": 1.0, "Mpa": 1.0, "mpa": 1.0, "N/mm2": 1.0, "kPa": 0.001},
    "count": {"人": 1.0},
    "angle": {"°": 1.0, "度": 1.0},
}
# Dimensions with one unit: a bound written without one (小于30) is read in it. Length,
# time and pressure have several (mm or m, min or h), so a bare number there is not.
SOLE_UNITS: dict[str, str] = {"temperature": "°C", "angle": "°", "percent": "%", "count": "人"}
# Longest first so mm / min win over m and °C over °.
UNIT_PATTERN = "|".join((
    "°C", "°", "度", "mm", "毫米", "cm", "厘米", "min", "mpa", "m", "米", "%", "MPa", "Mpa",
    "N/mm2", "kPa", "s", "秒", "h", "小时", "d", "天", "昼夜", "人",
))

# (canonical, surface forms); the longest form at a position wins.
MEMBERS: tuple[tuple[str, str], ...] = (
    ("条形基础", r"条形基础|条基|带形基础"),
    ("独立基础", r"独立基础|独立柱基"),
    ("筏板", r"筏板基础|筏形基础|筏基|筏板"),
    ("承台", r"承台"),
    ("基础梁", r"基础梁|地梁"),
    ("底板", r"基础底板|底板"),
    ("垫层", r"垫层"),
    ("基础", r"基础"),
    ("构造柱", r"构造柱"),
    ("框架柱", r"框架柱"),
    ("柱", r"柱"),
    ("圈梁", r"圈梁"),
    ("过梁", r"过梁"),
    ("连梁", r"连梁"),
    ("框架梁", r"框架梁"),
    ("主梁", r"主梁"),
    ("次梁", r"次梁"),
    ("梁", r"梁"),
    ("楼板", r"楼板|现浇板|顶板|屋面板|平台板"),
    ("楼梯", r"楼梯|梯段|踏步"),
    ("剪力墙", r"剪力墙"),
    ("外墙", r"外墙"),
    ("围墙", r"围墙"),
    ("填充墙", r"填充墙|砌体"),
    ("墙", r"墙体|墙"),
    ("后浇带", r"后浇带"),
    ("施工缝", r"施工缝"),
    ("地下室", r"地下室"),
    ("屋面", r"屋面"),
    # A bare 板 is a slab unless a formwork, sheet or board word ends in it.
    ("板", r"(?<![模钢木胶手跳垫挡铁膏夹隔托苯塑棉合平面盖侧压封识示牌踏])板(?![材凳])"),
)
# A generic member and the members that are kinds of it. When both are named
# (条形基础 under a 基础施工 heading) the specific member is the object.
MEMBER_FAMILIES: dict[str, tuple[str, ...]] = {
    "基础": ("条形基础", "独立基础", "筏板", "承台", "基础梁", "底板"),
    "柱": ("构造柱", "框架柱"),
    "梁": ("基础梁", "圈梁", "过梁", "连梁", "框架梁", "主梁", "次梁"),
    "墙": ("剪力墙", "外墙", "围墙", "填充墙"),
    "板": ("楼板", "底板", "筏板"),
}
MATERIALS: tuple[tuple[str, str], ...] = (
    ("混凝土", r"商品混凝土|预拌混凝土|混凝土|商品砼|砼|商混|拌[合和]物"),
    ("砂浆", r"水泥砂浆|砂浆"),
    ("水泥", r"水泥"),
    ("粗骨料", r"粗骨料|碎石|卵石|石子"),
    ("细骨料", r"细骨料|中砂|粗砂|细砂|河砂|机制砂"),
    ("粉煤灰", r"粉煤灰"),
    ("矿粉", r"矿渣粉|矿粉"),
    ("外加剂", r"外加剂"),
    ("减水剂", r"减水剂"),
    ("膨胀剂", r"膨胀剂"),
    ("防冻剂", r"防冻剂|抗冻剂"),
    ("早强剂", r"早强剂"),
    ("受压钢筋", r"受压(?:纵向)?钢筋|受压筋"),
    ("受拉钢筋", r"受拉(?:纵向)?钢筋|受拉筋"),
    ("箍筋", r"箍筋"),
    ("拉筋", r"拉筋"),
    ("分布筋", r"分布钢?筋"),
    ("插筋", r"插筋"),
    ("马凳", r"马[凳镫]筋?"),
    ("梯子筋", r"梯子筋"),
    ("主筋", r"主筋|纵筋|纵向钢筋|纵向受力钢筋"),
    ("钢筋", r"钢筋"),
    ("垫块", r"垫块"),
    ("套筒", r"套筒"),
    ("丝头", r"丝头"),
)
# Grades are kept as written: HRB400 and HPB300 bars, C30 and C35 concrete differ.
GRADE_OBJECT_PATTERN = (
    r"HPB\d{3}|HRBF?\d{3}E?|CRB\d{3}|(?<![A-Za-z0-9])C\d{2}(?!\d)"
    r"|[ⅠⅡⅢ]级钢筋?|[一二三]级钢筋?|(?<![A-Za-z])I{1,3}级钢筋?"
)
CONDITIONS: tuple[tuple[str, str], ...] = (
    ("冬期", r"冬期|冬季|冬施|负温|严寒|寒冷季节"),
    ("雨期", r"雨期|雨季|雨天"),
    ("高温", r"夏季|夏期|高温|炎热|暑期"),
    ("大体积", r"大体积"),
    ("抗渗", r"抗渗|防水混凝土"),
    ("一般结构", r"一般结构|非抗震"),
    ("抗震", r"抗震"),
    ("夜间", r"夜间"),
)
# Words that narrow a parameter to one case of its object. GB 50666 gives slump for
# pumped and non-pumped concrete and stirrup spacing inside and outside the densified
# zone; lap lengths go by bar diameter, and floors, the ±0.000 line and admixtures
# split grades and curing times the same way. Values under different ones are not compared.
# 泵送 qualifies only as a kind of concrete (泵送混凝土); 混凝土泵送 names the pumping step.
QUALIFIERS: tuple[tuple[str, str], ...] = (
    ("非泵送", r"非泵送"),
    ("泵送", r"(?<!非)泵送(?=混凝土|砼)"),
    ("非加密区", r"非加密区"),
    ("加密区", r"(?<!非)加密区"),
)
_FLOOR = r"\d{1,3}|[一二三四五六七八九十两]{1,3}"
# Written forms of the other qualifiers; consistency.py names a case from the groups
# (三层及以下 and 3层及以下 are one case, Φ12 and 直径12mm are one bar).
QUALIFIER_PATTERN = "|".join((
    rf"(?P<floor>{_FLOOR})\s*层\s*(?P<side>及?以[上下])",
    rf"(?P<low>{_FLOOR})\s*(?:~|～|-|—|–|至|到)\s*(?P<high>{_FLOOR})\s*层",
    r"(?:±\s*0(?:\.0+)?|正负零)\s*m?\s*(?P<zero>及?以[上下])",
    r"(?P<negated>[未不无])?掺(?:加|入|用|有)?(?P<admixture>[\u4e00-\u9fff]{1,6}?(?:剂|灰|粉))",
    r"直径\s*(?P<op>≥|≤|>|<|大于等于|小于等于|不大于|不小于|大于|小于)\s*(?P<bound>\d{1,2})",
    r"[ΦφфØ∅]\s*(?P<bar>\d{1,2})(?!\d)|直径\s*为?\s*(?P<size>\d{1,2})\s*mm",
))
# A clause quoting a code (规范规定…, 按《…》规定…, GB 50204 的规定) gives the code's value,
# not this project's. Preceded by a word of compliance (符合规范要求, 满足规范规定) it
# only says the project's value meets the code.
CODE_QUOTE_PATTERN = (
    r"(?:规范|规程|标准|《[^》]{1,60}》|(?:GB|JGJ|CJJ|CECS)\s*/?\s*T?\s*\d[\d.\-—]*)"
    r"(?:中|里|上)?(?:第[\d.]+条)?的?(?:规定|要求|明确|指出)"
)
CODE_COMPLIANCE_PATTERN = r"符合|满足|达到|执行|遵守|遵照|不违反"

# Quantities whose units have one dimension, as exponents of kg, m, s and A (GB 3100-1993):
# torque and bending moment are force × length (N·m), force is N, stress and strength are
# force over area (MPa = N/mm²). 压力 (a gauge reading or a force), 荷载 (kN, kN/m, kN/m²)
# and 承载力 (kN or kPa) rightly take several and are not listed; neither is a tool (力矩扳手).
PHYSICAL_QUANTITIES: tuple[tuple[str, tuple[int, int, int, int], str, str], ...] = (
    ("力矩", (1, 2, -2, 0), "N·m、kN·m", r"(?:拧紧|紧固|扭紧)?(?:扭矩|扭力矩|力矩)(?!扳手)值?|弯矩值?"),
    ("力", (1, 1, -2, 0), "N、kN", r"(?:张)?拉力(?!扳手)|拉拔力|抗拔力|轴[向心]?力|剪力|锚固力|顶推力"),
    ("强度", (1, -1, -2, 0), "MPa、N/mm²", r"应力|强度(?!等级)"),
    ("电流", (0, 0, 0, 1), "A", r"电流"),
    ("电压", (1, 2, -3, -1), "V", r"电压"),
    ("功率", (1, 2, -3, 0), "W、kW", r"功率"),
)
UNIT_DIMENSIONS: dict[str, tuple[int, int, int, int]] = {
    "N": (1, 1, -2, 0), "kgf": (1, 1, -2, 0), "Pa": (1, -1, -2, 0), "J": (1, 2, -2, 0),
    "W": (1, 2, -3, 0), "V": (1, 2, -3, -1), "A": (0, 0, 0, 1), "g": (1, 0, 0, 0), "t": (1, 0, 0, 0),
    "m": (0, 1, 0, 0), "s": (0, 0, 1, 0), "min": (0, 0, 1, 0), "h": (0, 0, 1, 0),
}
# kg/cm² has long stood for kgf/cm² on site.
UNIT_CONVENTIONS: dict[str, tuple[int, int, int, int]] = {"kg/cm2": (1, -1, -2, 0)}
DIMENSION_NAMES: dict[tuple[int, int, int, int], str] = {
    (1, 2, -2, 0): "力×长度", (1, 1, -2, 0): "力", (1, 0, -2, 0): "力/长度", (1, -1, -2, 0): "力/面积",
    (1, 3, -2, 0): "力×面积", (0, 0, 0, 1): "电流", (1, 2, -3, -1): "电压", (1, 2, -3, 0): "功率",
    (1, 0, 0, 0): "质量", (1, -3, 0, 0): "质量/体积", (0, 1, 0, 0): "长度", (0, 2, 0, 0): "面积",
    (0, 3, 0, 0): "体积", (0, 0, 1, 0): "时间", (0, 1, -1, 0): "速度",
}

# Materials a plan lists and then uses. Bar grades follow GB 1499.1-2017 (HPB300) and
# GB 1499.2-2018 (HRB400, HRBF400, the E of seismic bars is the same grade); plans still use
# the old class names: Ⅰ级 is HPB300 (HPB235 before 2008), Ⅱ级 HRB335, Ⅲ级 HRB400 (RRB400
# its quenched kind). Text runs through NFKC first, so Ⅲ arrives as III. A joint's class
# (Ⅰ级接头, A级接头) is not a bar grade: the old names count only before 钢. Neither is a
# seismic grade (抗震等级一级), a worker's (一级钢筋工) or a structure's (二级钢筋混凝土框架).
BAR_GRADE_PATTERN = r"(?<![A-Za-z])(?P<series>HPB|HRBF|HRB|RRB|CRB)\s*(?P<strength>\d{3})E?(?!\d)"
_OLD_BAR = (
    r"(?<![A-Za-z0-9])(?<!抗震)(?<!抗震等级)(?<!抗震等级为)(?P<old>{0})\s*级\s*"
    r"钢(?!丝|绞|管|板|材|结构|模|筋工|工|筋混凝土|筋砼)筋?"
)
OLD_BAR_PATTERN = _OLD_BAR.format("III|II|I|三|二|一|3|2|1")
OLD_BAR_GRADES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("I", "一", "1"), ("HPB300", "HPB235")),
    **dict.fromkeys(("II", "二", "2"), ("HRB335", "HRBF335")),
    **dict.fromkeys(("III", "三", "3"), ("HRB400", "HRBF400", "RRB400")),
}
# Electrodes by GB/T 5117-2012: E43xx, E50xx … or E43 written before 焊条.
ELECTRODE_PATTERN = r"(?<![A-Za-z0-9])E(?P<grade>43|50|55|60)(?:\d{2}(?!\d)|(?=\s*(?:型|系列)?焊条))"
ADMIXTURES: tuple[tuple[str, str], ...] = (
    ("减水剂", r"减水剂"), ("缓凝剂", r"缓凝剂"), ("早强剂", r"早强剂"), ("防冻剂", r"防冻剂|抗冻剂"),
    ("膨胀剂", r"膨胀剂"), ("引气剂", r"引气剂"), ("泵送剂", r"泵送剂"), ("速凝剂", r"速凝剂"),
    ("防水剂", r"防水剂"), ("阻锈剂", r"阻锈剂"),
)
# A row or line of a material list names its category in a short label cell (钢筋与焊条 | HRB400).
MATERIAL_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("钢筋", r"钢筋|钢材"), ("焊条", r"焊条|焊丝|焊材"), ("外加剂", r"外加剂"),
)


class GradeSystems(NamedTuple):
    """One object graded under a current standard and under the one it replaced.

    A pattern is (class, regex) and writes a grade (C30, 300号) or names the system (强度等级,
    标号); a group "g" holds the grade where the match also holds the words binding it to the
    object (接头等级为 | Ⅰ级). Where the old names map one to one onto current grades (Ⅰ级钢筋
    is HPB300) only names of one class are compared; elsewhere the class is "". ``kinds``
    (kind, words, counted) tell apart objects sharing the grade words: only a mechanical joint
    has Ⅰ/A grades, so a joint named welded is left out and one named neither way is uncertain.
    """

    object: str
    attribute: str
    word: str
    current: str
    old: str
    why: str
    kinds: tuple[tuple[str, str, bool], ...]
    current_patterns: tuple[tuple[str, str], ...]
    old_patterns: tuple[tuple[str, str], ...]


_JOINT_KIND = r"(?:钢筋)?(?:机械连接|机械|直螺纹|锥螺纹|螺纹|套筒挤压|挤压|套筒)(?:连接|套筒)?"
_JOINT_GRADED = (
    r"接头(?:的)?(?:性能)?(?:等级|级别)\s*(?:均|都)?\s*(?:应|须|必须)?\s*(?:为|达到|满足|不低于|不应低于|采用|按|:)?\s*"
)
_JOINT_REACHES = r"接头(?:的)?(?:性能)?\s*(?:均|都)?\s*(?:应|须|必须)?\s*(?:达到|满足|符合)\s*"
_JOINT_NEW = r"(?:III|II|I|[123一二三])"
_SAYS = r"\s*(?:应|宜)?\s*(?:为|采用|用|不低于|不应低于|不宜低于|:)?\s*"
_MORTAR_NEW = r"M(?:2\.5|5|7\.5|10|15|20|25|30)(?![\d.])"
_MORTAR_OLD = r"(?:10|25|50|75|100|150|200)\s*[号#]"
_CEMENT_NEW = r"(?:32|42|52|62)\.5R?(?!\d)"
_CEMENT_OLD = r"(?:225|275|325|425|525|625|725)\s*[号#]"
_CEMENT_KIND = r"(?:普通|矿渣|火山灰|粉煤灰|复合)?\s*(?:硅酸盐)?\s*"
_SEEPAGE = r"(?:4|6|8|10|12)(?!\d)"
# 强度等级或标号, 强度等级(原标号): both names at once, which pairs them.
_ALSO_OLD = r"(?:的)?强度等级\s*[(\[]?\s*(?:或|即|原|原称|旧称|俗称)?\s*标号"

GRADE_SYSTEMS: tuple[GradeSystems, ...] = (
    GradeSystems(
        "钢筋机械连接接头", "等级", "接头等级", "Ⅰ、Ⅱ、Ⅲ级", "A、B、C级",
        "JGJ 107-2010 起接头分Ⅰ、Ⅱ、Ⅲ级，此前的 2003 版分 A、B、C 级",
        (("机械连接", r"机械|螺纹|套筒|挤压", True), ("焊接", r"焊", False)),
        (
            ("", rf"(?<![A-Za-z0-9])(?P<g>{_JOINT_NEW}\s*级)\s*(?:{_JOINT_KIND})?\s*接头"),
            ("", rf"{_JOINT_GRADED}(?P<g>{_JOINT_NEW}\s*级)(?!钢)"),
            ("", rf"{_JOINT_REACHES}(?P<g>{_JOINT_NEW}\s*级)(?!钢)"),
        ),
        (
            ("", rf"(?<![A-Za-z0-9])(?P<g>[ABC]\s*级)\s*(?:{_JOINT_KIND})?\s*接头"),
            ("", rf"{_JOINT_GRADED}(?P<g>[ABC]\s*级)"),
            ("", rf"{_JOINT_REACHES}(?P<g>[ABC]\s*级)"),
        ),
    ),
    GradeSystems(
        "钢筋", "牌号", "钢筋牌号", "牌号", "旧称",
        "现行 GB 1499.1、GB 1499.2 按牌号（HPB300、HRB400 等）分，Ⅰ、Ⅱ、Ⅲ级钢筋是旧标准的叫法",
        (),
        (
            ("HPB300", r"(?<![A-Za-z])HPB\s*(?:300|235)(?!\d)"),
            ("HRB335", r"(?<![A-Za-z])HRBF?\s*335E?(?!\d)"),
            ("HRB400", r"(?<![A-Za-z])(?:HRBF?|RRB)\s*400E?(?!\d)"),
        ),
        (
            ("HPB300", _OLD_BAR.format("I|一|1")),
            ("HRB335", _OLD_BAR.format("II|二|2")),
            ("HRB400", _OLD_BAR.format("III|三|3")),
        ),
    ),
    GradeSystems(
        "混凝土", "强度", "混凝土强度", "强度等级", "标号",
        "现行标准混凝土按强度等级（C30 等）分，标号（300号等）是旧标准的叫法",
        (),
        (
            ("", r"(?:混凝土|砼)(?:的)?(?:设计)?强度等级"),
            ("", r"(?<![A-Za-z0-9])C(?:15|[2-7][05]|80)(?![\d@])"),
        ),
        (
            ("", rf"(?:混凝土|砼)(?:的)?(?:强度)?标号(?:{_SAYS}[1-6]\d0\s*[号#])?"),
            ("", r"(?<![\d.])[1-6]\d0\s*[号#]\s*(?:混凝土|砼)"),
            ("", rf"(?:混凝土|砼){_SAYS}[1-6]\d0\s*[号#]"),
            ("", rf"(?:混凝土|砼){_ALSO_OLD}"),
        ),
    ),
    GradeSystems(
        "砂浆", "强度", "砂浆强度", "强度等级", "标号",
        "现行标准砂浆按强度等级（M5、M7.5 等）分，标号（50号、75号等）是旧标准的叫法",
        (),
        (
            ("", rf"砂浆(?:的)?(?:设计)?强度等级(?:{_SAYS}{_MORTAR_NEW})?"),
            ("", rf"(?<![A-Za-z0-9]){_MORTAR_NEW}\s*(?:水泥|混合|砌筑|抹灰|防水|干混|预拌|专用)?\s*砂浆"),
            ("", rf"砂浆{_SAYS}{_MORTAR_NEW}"),
        ),
        (
            ("", rf"砂浆(?:的)?(?:强度)?标号(?:{_SAYS}{_MORTAR_OLD})?"),
            ("", rf"(?<![\d.]){_MORTAR_OLD}\s*(?:水泥|混合|砌筑|抹灰)?\s*砂浆"),
            ("", rf"砂浆{_SAYS}{_MORTAR_OLD}"),
            ("", rf"砂浆{_ALSO_OLD}"),
        ),
    ),
    GradeSystems(
        "水泥", "强度", "水泥强度", "强度等级", "标号",
        "现行 GB 175 水泥按强度等级（42.5 等）分，标号（425号等）是旧版的叫法",
        (),
        (
            ("", rf"水泥(?:的)?强度等级(?:{_SAYS}{_CEMENT_NEW})?"),
            ("", rf"(?<![\d.]){_CEMENT_NEW}\s*(?:级|强度等级)?\s*(?:的)?\s*{_CEMENT_KIND}水泥"),
            ("", rf"P\s*[·.]\s*(?:O|S|P|F|C|I|II)\s*{_CEMENT_NEW}"),
        ),
        (
            ("", rf"水泥(?:的)?(?:强度)?标号(?:{_SAYS}{_CEMENT_OLD})?"),
            ("", rf"(?<![\d.]){_CEMENT_OLD}\s*{_CEMENT_KIND}水泥"),
            ("", rf"水泥{_SAYS}{_CEMENT_OLD}"),
            ("", rf"水泥{_ALSO_OLD}"),
        ),
    ),
    GradeSystems(
        "混凝土", "抗渗等级", "抗渗等级", "抗渗等级", "抗渗标号",
        "现行标准抗渗等级写作 P6、P8 等，抗渗标号和 S6、S8 是旧标准的写法",
        (),
        (
            ("", rf"抗渗等级(?:{_SAYS}P{_SEEPAGE})?"),
            ("", rf"抗渗{_SAYS}P{_SEEPAGE}"),
            ("", rf"(?<![A-Za-z0-9])P{_SEEPAGE}\s*(?:级)?\s*抗渗"),
            ("", rf"(?<=C\d\d)\s*P{_SEEPAGE}"),
        ),
        (
            ("", rf"抗渗(?:等级|标号)?{_SAYS}S{_SEEPAGE}"),
            ("", r"抗渗标号"),
            ("", rf"(?<![A-Za-z0-9])S{_SEEPAGE}\s*(?:级)?\s*抗渗"),
            ("", rf"(?<=C\d\d)\s*S{_SEEPAGE}"),
        ),
    ),
    GradeSystems(
        "钢材", "牌号", "钢材牌号", "牌号", "旧牌号",
        "现行 GB/T 700、GB/T 1591 用 Q235、Q345（Q355）等牌号，A3、16Mn 是旧标准的叫法",
        (),
        (
            ("Q235", r"(?<![A-Za-z0-9])Q235(?:-?[A-D])?(?!\d)"),
            ("Q345", r"(?<![A-Za-z0-9])Q3[45]5(?:-?[A-E])?(?!\d)"),
        ),
        (
            ("Q235", r"(?<![A-Za-z0-9])A3(?:号)?钢"),
            ("Q345", r"(?<![A-Za-z0-9])16\s*Mn(?:R|q)?(?![A-Za-z])"),
        ),
    ),
)

# Use categories read from the overview, and the words that belong to only one of them.
USE_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("住宅", ("住宅", "公寓", "宿舍", "商品房", "安置房", "居住")),
    ("工业", ("车间", "厂房", "仓库", "库房", "工业", "生产")),
    ("学校", ("学校", "校舍", "校区", "校园", "院校", "学生", "教学", "教室", "教育", "实验楼", "幼儿园")),
    ("医院", ("医院", "门诊", "病房", "住院")),
    ("办公", ("办公", "写字楼")),
    ("商业", ("商业", "商场", "酒店", "宾馆", "超市")),
)
USE_WORDS: tuple[tuple[str, str], ...] = (
    ("住宅", r"每户|分户|户型"),
    ("学校", r"校内|校园"),
    ("医院", r"病房"),
)
# Attributives that put a building or its users around the site rather than in it.
SURROUNDINGS_PATTERN = r"周边|周围|附近|邻近|临近|相邻|紧邻|毗邻|靠近|过往|已建|隔壁|对面|[东西南北](?:侧|面|边)(?:为|是|有)"
# Remarks on where a method applies (施工电梯适用于高层建筑) say nothing about this building.
GENERAL_REMARK_PATTERN = r"适用于|适合于?|多用于|常用于|一般用于|主要用于|可用于"
# GB 50352-2019 §3.1.2 counts residential buildings over 27 m and other buildings
# over 24 m as high-rise. The overview's building height is used when it gives one;
# otherwise fewer than 10 storeys is read as not high-rise.
HIGH_RISE_HEIGHT_M = 24.0
HIGH_RISE_STOREYS = 10
HIGH_RISE_PATTERN = r"(?<![最提])超?高层(?![次面])"

_PREFECTURES: dict[str, str] = {
    "北京": "", "天津": "", "上海": "", "重庆": "",
    "河北": "石家庄 唐山 秦皇岛 邯郸 邢台 张家口 承德 沧州 廊坊 衡水",
    "山西": "太原 阳泉 晋城 朔州 晋中 运城 忻州 临汾 吕梁",
    "内蒙古": "呼和浩特 乌海 赤峰 通辽 鄂尔多斯 呼伦贝尔 巴彦淖尔 乌兰察布",
    "辽宁": "沈阳 大连 鞍山 抚顺 本溪 丹东 锦州 营口 阜新 辽阳 盘锦 铁岭 葫芦岛",
    "吉林": "长春 辽源 通化 白山 松原 白城",
    "黑龙江": "哈尔滨 齐齐哈尔 鸡西 鹤岗 双鸭山 大庆 伊春 佳木斯 七台河 牡丹江 黑河 绥化",
    "江苏": "南京 无锡 徐州 常州 苏州 南通 连云港 淮安 盐城 扬州 镇江 泰州 宿迁",
    "浙江": "杭州 宁波 温州 嘉兴 湖州 绍兴 金华 衢州 舟山 台州 丽水",
    "安徽": "合肥 芜湖 蚌埠 淮南 马鞍山 淮北 铜陵 安庆 黄山 滁州 阜阳 宿州 六安 亳州 池州 宣城",
    "福建": "福州 厦门 莆田 三明 泉州 漳州 南平 龙岩 宁德",
    "江西": "南昌 景德镇 萍乡 九江 新余 鹰潭 赣州 吉安 宜春 抚州 上饶",
    "山东": "济南 青岛 淄博 枣庄 东营 烟台 潍坊 济宁 泰安 威海 临沂 德州 聊城 滨州 菏泽",
    "河南": "郑州 洛阳 平顶山 安阳 鹤壁 新乡 焦作 濮阳 许昌 漯河 三门峡 南阳 商丘 信阳 周口 驻马店",
    "湖北": "武汉 黄石 十堰 宜昌 襄阳 鄂州 荆门 孝感 荆州 黄冈 咸宁 随州",
    "湖南": "长沙 株洲 湘潭 衡阳 邵阳 岳阳 常德 张家界 益阳 郴州 永州 怀化 娄底",
    "广东": "广州 韶关 深圳 珠海 汕头 佛山 江门 湛江 茂名 肇庆 惠州 梅州 汕尾 河源 阳江 清远 东莞 潮州 揭阳 云浮",
    "广西": "南宁 柳州 桂林 梧州 北海 防城港 钦州 贵港 玉林 百色 贺州 河池 崇左",
    "海南": "海口 三亚 三沙 儋州",
    "四川": "成都 自贡 攀枝花 泸州 德阳 绵阳 广元 遂宁 内江 乐山 南充 眉山 宜宾 达州 雅安 巴中 资阳",
    "贵州": "贵阳 六盘水 遵义 毕节 铜仁",
    "云南": "昆明 曲靖 玉溪 昭通 丽江 临沧",
    "西藏": "拉萨 日喀则 昌都 林芝 那曲",
    "陕西": "西安 铜川 宝鸡 咸阳 渭南 汉中 榆林 商洛",
    "甘肃": "兰州 嘉峪关 金昌 武威 张掖 平凉 酒泉 庆阳 陇南",
    "青海": "西宁 海东",
    "宁夏": "银川 石嘴山 吴忠",
    "新疆": "乌鲁木齐 克拉玛依 吐鲁番 哈密",
    "台湾": "", "香港": "", "澳门": "",
}
PLACE_PROVINCE: dict[str, str] = {
    name: province
    for province, cities in _PREFECTURES.items()
    for name in (province, *cities.split())
}
_DIRECTIONS = "东西南北"
# Position words a direction forms with the next character (南侧, 北岸, 东边, 西面 …), and
# characters that form one with the direction after them (以西, 东南).
_POSITION_AFTER = "侧岸边面端部坡段麓角"
_LOCATIVE_BEFORE = "以" + _DIRECTIONS
_ADMINISTRATIVE = re.compile(r"省|市|县|区(?![域段间])")
# Characters that turn a place name into part of another word: 加大连接, 南阳台, 完成都要.
_NOT_FOLLOWED_BY = {"大连": "接续", "南通": "道风", "南阳": "台光", "南平": "台面", "三明": "治", "西安": "装排放"}
_NOT_PRECEDED_BY = {"成都": "完形达组构做促造生变合建改养分集落赞", "重庆": "隆"}
# Text after a place name that makes it a company or supplier rather than the
# project's location (used with match(text, pos)).
COMPANY_TAIL = re.compile(r"[^,;。:、()《》\s]{0,12}?(?:公司|集团|有限|股份|厂|商行|供应商|供货商|生产商|经销商)")
# Text after a place name that makes it where a material comes from (江西赣江中砂, 河北产).
MATERIAL_ORIGIN = re.compile(
    r"(?:省|市|地区)?(?:产|出产)"
    r"|[^,;。:、()《》\s]{0,6}?(?:砂|碎石|卵石|石子|石料|水泥|钢材|钢筋|木材|石灰|粉煤灰|矿粉)"
)


def place_pattern() -> re.Pattern[str]:
    names = sorted(PLACE_PROVINCE, key=len, reverse=True)
    return re.compile("|".join(re.escape(name) for name in names))


def is_place_mention(text: str, start: int, name: str) -> bool:
    """False where the name is only part of other words (东南通道 is not 南通, 沿河南侧 is not 河南)."""

    end = start + len(name)
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    if _ADMINISTRATIVE.match(text, end):
        return True
    if name[0] in _DIRECTIONS and before and before in _LOCATIVE_BEFORE:
        return False
    if name[-1] in _DIRECTIONS and after and after in _POSITION_AFTER:
        return False
    if after and after in _NOT_FOLLOWED_BY.get(name, ""):
        return False
    return not (before and before in _NOT_PRECEDED_BY.get(name, ""))


__all__ = [
    "ADMIXTURES",
    "BAR_GRADE_PATTERN",
    "CODE_COMPLIANCE_PATTERN",
    "CODE_QUOTE_PATTERN",
    "COMPANY_TAIL",
    "CONDITIONS",
    "DIMENSION_NAMES",
    "ELECTRODE_PATTERN",
    "GENERAL_REMARK_PATTERN",
    "GRADE_OBJECT_PATTERN",
    "GRADE_SYSTEMS",
    "GradeSystems",
    "HIGH_RISE_HEIGHT_M",
    "HIGH_RISE_PATTERN",
    "HIGH_RISE_STOREYS",
    "MATERIALS",
    "MATERIAL_CATEGORIES",
    "MATERIAL_ORIGIN",
    "MEMBERS",
    "MEMBER_FAMILIES",
    "OLD_BAR_GRADES",
    "OLD_BAR_PATTERN",
    "PHYSICAL_QUANTITIES",
    "PLACE_PROVINCE",
    "QUALIFIERS",
    "QUALIFIER_PATTERN",
    "QUANTITIES",
    "SOLE_UNITS",
    "SPACING_PATTERN",
    "SPACING_SUBJECTS",
    "SURROUNDINGS_PATTERN",
    "UNITS",
    "UNIT_CONVENTIONS",
    "UNIT_DIMENSIONS",
    "UNIT_PATTERN",
    "USE_CATEGORIES",
    "USE_WORDS",
    "is_place_mention",
    "place_pattern",
]
