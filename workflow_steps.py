"""Versioned checkpoints for CAD jobs; a completed step is not a release approval."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from time import monotonic

from connections import WorkbenchError, save_json

MANIFEST = '工作流.json'
CAD_MANIFEST = 'CAD步骤.json'
INPUT = '输入证据.json'
TRIAGE = '输入审阅.json'
MODEL_PLAN = '建模执行记录.json'
PDF_PREVIEW = '图纸页预览.jpg'
ASSEMBLY = '装配结构.json'
DRAWING_PLAN = '出图方案.json'
ARTIFACTS = (MANIFEST, CAD_MANIFEST, INPUT, TRIAGE, MODEL_PLAN, ASSEMBLY, DRAWING_PLAN, PDF_PREVIEW)

INTAKE = ('intake', '核对输入与版本', ())
READ = ('read', '提取原生证据', ('intake',))
CLASSIFY = ('classify', '分类与证据审阅', ('read',))
BUILD = ('cad', '执行本地 CAD', ('intake',))
PUBLISH = ('publish', '核验并发布文件', ('cad',))
LOCAL_STEPS = {
    'cad_to_sw': (INTAKE, READ, CLASSIFY, ('plan', '确定基准与特征方案', ('classify',)),
                  ('cad', BUILD[1], ('plan',)), PUBLISH),
    'sw_to_cad': (INTAKE, BUILD, PUBLISH),
}
SOLIDWORKS_STEPS = {
    'cad_to_sw': (('setup', '检查零件模板', ()), ('base', '约束主草图并生成基体', ('setup',)),
                  ('holes', '约束孔位草图并贯穿切除', ('base',)),
                  ('save', '重建并保存原生零件', ('holes',)),
                  ('reopen', '重开零件并核验实体和特征树', ('save',))),
    'sw_to_cad': (('inspect', '读取模型、配置和装配引用', ()),
                  ('projection', '确定投影与剖视需求', ('inspect',)),
                  ('layout', '比较图框、比例与标注后占比', ('projection',)),
                  ('drawing', '创建原生工程图与标注', ('layout',)),
                  ('exchange', '核验并导出 DWG、DXF 和 PDF', ('drawing',)),
                  ('reopen', '重开工程图与复核引用', ('exchange',))),
}
CYLINDER_INTERSECTION_STEPS = (
    ('setup', '检查零件模板', ()), ('base', '约束草图并生成两根正交圆柱', ('setup',)),
    ('combine', '生成正交圆柱的交集', ('base',)), ('save', '重建并保存原生零件', ('combine',)),
    ('reopen', '重开并核验圆柱、尺寸和特征树', ('save',)),
)
STEPPED_SHAFT_STEPS = (
    ('setup', '检查零件模板', ()), ('base', '约束轴截面并回转', ('setup',)),
    ('keyways', '按移出断面切除并核验键槽', ('base',)),
    ('save', '重建并保存原生轴零件', ('keyways',)),
    ('reopen', '重开并核验轴、键槽与特征树', ('save',)),
)
TURNED_SLEEVE_STEPS = (
    ('setup', '检查零件模板', ()), ('base', '约束轴套半剖截面并回转，加装饰螺纹线', ('setup',)),
    ('keyways', '按槽宽和槽底切除并核验键槽', ('base',)),
    ('save', '重建并保存原生轴套零件', ('keyways',)),
    ('reopen', '重开并核验驱动尺寸、锥孔、台阶孔、螺纹和键槽', ('save',)),
)
TURNED_SHAFT_STEPS = (
    ('setup', '检查零件模板', ()), ('base', '约束回转轴外轮廓并回转，加装饰螺纹线', ('setup',)),
    ('features', '切除键槽与横向贯通孔', ('base',)),
    ('save', '重建并保存原生轴类零件', ('features',)),
    ('reopen', '重开并核验驱动尺寸、外锥、螺纹、环槽、键槽与横向孔', ('save',)),
)
FLANGED_COVER_STEPS = (
    ('setup', '检查零件模板', ()), ('base', '约束端盖半剖截面并回转', ('setup',)),
    ('holes', '切除分度圆螺栓通孔与沉孔阵列', ('base',)),
    ('save', '重建并保存原生端盖零件', ('holes',)),
    ('reopen', '重开并核验体积、台阶孔、锥面、倒角、圆角与螺栓孔阵列', ('save',)),
)
NOTCHED_BUSHING_STEPS = (
    ('setup', '检查零件模板', ()), ('base', '约束衬套半剖截面并回转，加内螺纹装饰线', ('setup',)),
    ('notch', '双向贯穿切除偏心圆柱缺口', ('base',)),
    ('save', '重建并保存原生衬套零件', ('notch',)),
    ('reopen', '重开并核验体积、外圆、通孔、内螺纹与偏心缺口', ('save',)),
)
LEVER_HANDLE_STEPS = (
    ('setup', '检查零件模板', ()), ('hub', '约束球头截面并回转主体与中心孔', ('setup',)),
    ('arm', '约束倾斜锥杆与端球并回转合并', ('hub',)),
    ('features', '切除横向销通孔并加过渡圆角', ('arm',)),
    ('save', '重建并保存原生手柄零件', ('features',)),
    ('reopen', '重开并核验体积、球面、锥杆、中心孔与销孔', ('save',)),
)
HANDWHEEL_STEPS = (
    ('setup', '检查零件模板', ()), ('base', '回转手轮轮毂与圆环轮缘', ('setup',)),
    ('spokes', '回转倾斜轮辐并圆周阵列合并', ('base',)),
    ('features', '切除轮毂键槽与轮缘手柄螺纹孔', ('spokes',)),
    ('save', '重建并保存原生手轮零件', ('features',)),
    ('reopen', '重开并核验体积、包络、草图与特征树', ('save',)),
)
TAILSTOCK_BODY_STEPS = (
    ('setup', '检查零件模板', ()),
    ('body', '拉伸底座立板、水平套筒与竖直夹紧凸台', ('setup',)),
    ('cavity', '切除立板拱形空腔、主通孔与夹紧衬套孔', ('body',)),
    ('holes', '切除端面螺栓孔、顶部螺孔与底座安装孔组', ('cavity',)),
    ('save', '重建并保存原生尾架体零件', ('holes',)),
    ('reopen', '重开并核验体积、包络、草图与特征树', ('save',)),
)
MODEL_ROLES = {'interpret': '输入理解', 'plan': '方案规划', 'review': '复核'}
MODEL_STEPS = (INTAKE, READ, CLASSIFY,
               ('interpret', MODEL_ROLES['interpret'], ('classify',)),
               ('plan', MODEL_ROLES['plan'], ('interpret',)),
               ('review', MODEL_ROLES['review'], ('plan',)),
               ('report', '汇总候选方案', ('review',)))


# IDs interpret/plan/review retain the corresponding overrides from older settings.
MODEL_PHASES = {
    'cad_to_sw': (
        ('intake_review', '图纸预检',
         '锁定本次零件或装配的页、视图、版次、单位、标题栏比例和投影法。'
         '图框、印章、水印、题干、答案、示意图及邻件属于背景，只有明确关联且适用的要求才纳入依据。'
         'PDF 只分析选中的物理页，照片只分析本次选中的单张源图。若图像仅有印章、文字或模板，明确记录无零件图并停在预检。'
         '定位无零件、缺页、未知单位或相互矛盾的范围；无法确认目标时列为阻塞。', 'interpret'),
        ('interpret', '图元与尺寸取证',
         '建立目标特征的尺寸台账，逐项记录视图、标注值、单位、原生测量值、覆盖值、比例和证据 ID。'
         '核查孔径、孔位、深度或贯穿等关键参数。孔标注明确写有「通孔」「贯穿」「THRU」字样或全剖孔壁连通两端面时即构成有效贯穿证据。'
         '轮毂/内孔键槽按 GB/T 1095 区分槽宽 b（较小跨槽尺寸）与孔最远侧至槽底尺寸 d+t₂（勿将 d+t₂ 误作槽宽）。'
         '全剖端盖与法兰中的沉孔、台阶应沿尺寸界线核对起止面，区分沉孔深度与凸缘厚或总长。筛除图框尺寸、邻件尺寸和题面答案；'
         '扫描页或照片以实际尺寸文字及引线为证，写明视图和图中位置，PDF 另记页码。照片裁切或透视导致关键标注不明时要求补图。'
         '两根等径同心正交圆柱相交时，两个圆形视图直径与第三视图的方形跨度及对角相贯线即可共同确定三向包络，无需在方形视图重复标注另一边长。'
         '屏幕距离、参考尺寸和未经确认的显示覆盖值不能充当驱动尺寸。', 'interpret'),
        ('classify_views', '视图与轮廓分析',
         '对齐目标件的投影、剖视和局部图，交接闭合轮廓、孔轴、深度、台阶、圆角及方向。'
         '把中心线、尺寸线、剖面线和其他零件轮廓从实体边界中排除。用独立视图或明确标注核对遮挡特征，'
         '仅见孔口时保留孔深和终止方式待确认；多解、缺尺寸及矛盾入阻塞清单。', 'interpret'),
        ('plan', '基准与特征规划',
         '分别说明建模坐标基准与图纸功能基准。交接有证据的原点、基准面/轴、轮廓、驱动参数和特征依赖。'
         '每个候选特征都映射到目标件证据，列出因缺尺寸或歧义而不能生成的特征。'
         '装配任务按零件拆分，列出有依据的配合和自由度。', 'plan'),
        ('feature_checks', '草图与建模方案',
         '逐草图给出闭环、几何关系、驱动尺寸、剩余自由度和核验方法，禁用整体固定掩盖欠约束。'
         '逐特征复核方向、孔深与贯穿依据、终止条件、实体数和可编辑特征树。'
         '清除图框、文字或其他无关轮廓，给出重开后的草图及几何回读项目。', 'plan'),
        ('review', '重建与交付复核',
         '独立对照目标件原图，逐项检查包络、各视图轮廓、孔位孔径孔深、方向、实体数和体积，'
         '列出重建和重开后的驱动尺寸、约束及特征树需怎样实测。'
         '漏做、做错、夹带无关几何及未解决的尺寸歧义分别列明；局部模型按已验证范围说明。', 'review'),
    ),
    'sw_to_cad': (
        ('interpret', '模型与装配取证',
         '核对目标模型、活动配置、实体和所属零件，列出外形、轴孔、台阶、安装面、圆角及未知曲面。'
         '每个孔区分孔径、轴线位置、深度和贯穿范围；包围盒及特征名称仅用于定位待核对项。'
         '区分几何名义值、已确认设计要求和未知值，排除非目标模型或配置的信息。', 'interpret'),
        ('plan', '投影与视图规划',
         '按目标件的特征选主视图和最少必要正投影；已有投影要求优先，否则沿用第一角法，核对视图位置与投影符号。'
         '阶梯轴若主视图可表达各轴段和键槽长度位置，且各键槽宽度与槽底位置可由移出断面表达，采用主视图配必要的移出断面。'
         '每个视图说明独有作用。比较相反方向的投影，优先选能直接看见凸台、杆端或孔口的一面。为遮挡的孔深、台阶或内腔规划真实剖视或局部图，'
         '俯视可定位各结构时，比较俯视配直剖或阶梯剖。错列关键孔、槽或台阶须用实测轴线和剖切位置确定路径，能表达完整即省去其他投影。'
         '按要表达的特征选剖切站位，核对切到的轴线、壁、筋或支脚以及箭头、代号和剖面线。斜面实形用沿该面法向的向视，核对向视箭头和投影变换。'
         '原生视图表达不足时，把待补图元及其来源、视图坐标、纸面比例和验证方法交给 AutoCAD。'
         '移出断面在同一剖切站位的轮廓两侧各画短粗线，两支箭头从短粗线外端同向引出。成对字母对应断面标题，断面槽口与观察方向一致。轴测仅辅助。', 'plan'),
        ('layout', '图框与比例规划',
         '有预设 DWG 时只用已配置的纸幅试排，逐版核对所选图框和原图签。以实际内框和图签边界留位，比较适用纸幅和标准比例。'
         '单独评估主视图纸上尺寸、视图间距和有效绘图区留白。'
         '图形偏小或有可利用的大块空白时试更大比例、紧凑纸幅或重排视图。细长轴件比较轴线横排和竖排，所选主视优先直接显示径向孔口。等厚板比较宽面与厚度视图并排或上下排列。毫米级零件可比较 10:1、20:1 等试排结果。'
         '只有一幅主视图时，按含尺寸和技术要求的外包居中，核对是否可放大。'
         '分别核对图签与主视图的模型比例、PDF 打印比例及纸幅；局部采用独立比例时就近标注。'
         '外置轴径、剖切箭头和成对字母、技术要求分别留位。先预排剖切标记邻近的尺寸组，再放同向总尺寸。检查压线、裁切、图签重叠和模板残留；换大纸或拆页时说明原因。', 'plan'),
        ('annotation', '标注、明细与序号',
         '按目标件逐特征列标注覆盖：外形和凸台直径、总高及阶高、孔径与数量、孔位基准或分度圆、孔深或贯穿、'
         '圆角和倒角。弧槽另核对槽宽、弧半径、角向起止、圆心定位和贯穿或深度。给出对应视图、定位基准与来源；'
         '阶梯轴逐段列轴径和轴向尺寸链，逐槽列长、位置、宽和槽底位置，另核对环槽宽深、圆角与倒角；在 AutoCAD 补齐投影中缺少的断面和尺寸。'
         '端部或相邻轴径有遮挡时放到主视外侧，同侧小径靠内、大径靠外。尺寸界线从该轴段的完整圆柱轮廓引出；尺寸线、界线和数字避开其他轴段和键槽。'
         '同轴孔径靠近排列时，先检查完整标注文字能否放进两侧尺寸界线。空间不足时移动标注，或把能明确关联的深度集中写入技术要求，保留原生孔径尺寸。'
         '孔向导螺纹孔分别核对 thread_depth_mm 与 tap_drill_depth_mm，标明螺纹规格及各自适用的深度。螺纹精度等级只用已有证据。'
         '实体扫掠螺纹用轴向剖面核对牙顶、牙底、实际螺距和有效起止位置，辨别倒角、退刀或台肩造成的截断。规格核实后按简化画法标注，冲突项留在核验记录。'
         '球面螺旋扫掠件量取实际中心线和端部截面，核对球半径、轴向节距、圈数、旋向和端部位置，确认上游螺旋构造值是否适用于成品。'
         '孔向导的贯穿设定须对照实际剖面，核对孔穿入的槽或空腔、各段剩余材料和孔口位置。邻近的螺纹孔、沉孔及普通盲孔按孔位逐一对应实体与特征。'
         '钣金成形尺寸按实体回读板厚、内弯半径和翻边高度。需要展开时读取原生展开配置，核对封闭轮廓、折弯中心线、方向及角度。'
         '默认倒角和圆角集中写入技术要求，统一值用短句“未注圆角为 R1.5”“未注倒角为 1×45°”。规格不同才注明部位，同一特征只写一次。'
         '总尺寸备注、中心线和尺寸文字不能代替可编辑尺寸。'
         '检查漏标、重标、封闭尺寸链及标到隐藏线。按预设图签的现有栏位填写有依据的值。停用自加页脚和审阅水印，旧稿和诊断留在核验记录。'
         '明细和序号限装配；本阶段按名义尺寸出图。用户要求标注材料、公差、配合或粗糙度时再核对来源。', 'plan'),
        ('exchange', 'DWG、DXF 与 PDF 核对',
         '安排逐格式回读：原生可编辑尺寸与 DWG/DXF 的 DIMENSION 类型、定义点、数值、数量一致，'
         'PDF 实查纸幅、预设图框边界、图签、比例、字形、线型线宽、剖面线、标注丢失和裁切。检查中心线是否与本视图结构对应且伸出适当。'
         '逐块查看 PDF 中的剖切材料是否确实打印了剖面线，孔槽内应留空。发现漏印时核查填充外边界、图层打印状态和样式，修正后重新打印。'
         'AutoCAD 补绘前记录全剖原生可见轮廓。逐条保留切面后的孔口、台阶后缘、短端边、倒角和相交边。'
         '填充边界只用于剖面线。移出断面仅表达该站位断面。补绘或删线须有几何依据，重开 DWG、DXF 并放大最终 PDF 核对。'
         '将投影轮廓与模型可见边对应，清除误投影的参考草图线。放大最终 PDF 核对坐标表各行的正负号和说明与轮廓的净距。'
         '打印稿放大核对尺寸文字与技术要求、表格、尺寸界线、中心线及实体轮廓之间的净距。对自动移到箭头外的尺寸文字，逐个检查是否穿过相邻尺寸界线。交叠位置重排后重新打印。'
         '孔径引线与孔位尺寸分侧试排，同区核对箭头、引线、尺寸界线及字形；移位后重新检查最终打印稿。'
         '逐一核对成图的 R、SR 和直径前缀，处理原生尺寸重复前缀。外引半径终止于目标圆弧，关闭无用的孤立圆心标记。'
         '扫描非目标零件、装配明细、旧图签内容、占位或执行过程文字，指出所在文件、视图及修正方式。', 'review'),
        ('review', '原生图重开与交付复核',
         '终审先只凭成图（最终 PDF），列出外形、台阶、槽和各孔组的尺寸、基准与终止方式，再与模型逐项对照。对漏项写出视图、部位和返修阶段。'
         '实操重建从最终 PDF 另建模型。保存重开后复测包络、关键特征和体积，再做端视和剖视回投。执行记录须保留图上输入、重开实测和回投证据。'
         '核对原生引用、配置及交换文件显示；标出与当前件无关的内容及有证据的国标不符合项。'
         '只有图形、尺寸、线型、版面和重开证据齐全才具备进一步工程验收条件，制造依据缺项须保留。', 'review'),
    ),
}

# The work prompt and its independent review use the same ordered checks.
STAGE_CHECKS = {
    'sw_to_cad': {
        'interpret': ('核对源件、活动配置和实体归属，排除邻件与其他配置。',
                      '源件含曲面或零体积实体时逐体核对可见性、边界和特征定义。按已确认几何表达曲面与开口，缺少的壁厚和封闭条件须保留待确认。',
                      '先按特征记录外形、台阶、孔槽的大小、定位、方向和终止方式。用闭合边界环和侧壁终止核对孔窗，结合曲面和剖面区分外轮廓圆弧、旋切槽及过渡圆角。缺项记录待测位置。'),
        'plan': ('比较正投影、剖视、断面及局部放大各自覆盖的特征。仅保留有独有作用的视图，列出每幅图负责表达的特征和尺寸。',
                 '比较直剖和阶梯剖的剖切路径，按实测轴线、切到的特征及投射方向取舍。直剖覆盖完整时采用直剖。',
                 '为斜面实形取面法向向视。用投影变换核对法向和图上箭头，剖切站位以表达目的及切到的实体特征为准。',
                 '内外均为完整同轴圆柱、只有直通孔和两个端面的圆环，可只用轴向全剖标内径、外径和厚度。带盲槽的盘件剖过槽底，核对切入端面和剩余壁厚。',
                 '按特征确定用 SolidWorks 原生出图或 AutoCAD 补绘，交接待绘的视图或尺寸、实测几何、比例和定位基准。核对计划中每项有最终文件的检查方式。',
                 '有同轴外台阶、直通主孔和法兰孔时，评估轴向主视图配沿轴剖视。只有平面、整圆、孔轴及端部证据一致才可省略其他视图。',
                 '斜交管件优先用穿过两轴的纵剖表达连通处，端视仅保留确定剖切位置所需的投影。缩小端视时在图旁单独标比例，并按对应倍率换算剖切草图坐标。',
                 '纵剖难以表示开口槽的斜壁、槽底或沉孔外形时，用实测断面的边界在 AutoCAD 补绘对应移出断面。',
                 '孔和台阶的内部结构可表达，核对剖切位置、轴线、方向和代号。逐个核对轴上键槽与对应移出断面，主视加断面能完整表达时移除冗余投影。剖视代号与尺寸线应有独立留白。'),
        'layout': ('视图、尺寸、引线、剖切符号和技术要求就位后比较纸幅和标准比例。优先缩减无效留白，保留标注空间和读图间距。',
                   '用轮廓纸上宽高和上、下、左、右留白判断排布，图框、图签和装饰文字不计入零件占比。占比只作诊断，核对留白能否用于放大或清楚标注。',
                   '已有成图时，候选版面返修只从本地试排通过的组合选择，重新绘制并核验实际输出，避免重复尝试已检查的组合。',
                   '保留预设图框、内框、图签和栏名，逐项核对视图、尺寸和技术要求是否避开图签。用已知模型长度、比例栏和 PDF 实际纸幅交叉核对。'),
        'annotation': ('逐特征核对外形、台阶、孔径、孔数、孔位、孔深或贯穿及适用的圆角倒角，逐项定位尺寸对象和基准。',
                       '只有轮廓或没有可编辑尺寸时退回标注。多实体单零件逐实体核对轮廓尺寸、厚度与相对定位；弧槽核对槽宽、圆心和弧长或角向定义。',
                       '阶梯轴逐段复核轴径及轴向尺寸链，逐槽复核长度、轴肩定位和断面内的宽度、槽底位置，漏项退回 AutoCAD 补绘。',
                       '锥面上的键槽按断面实测给出槽底距轴线或对边的定位，核对槽底方向。相贯钻孔分别核对圆柱段、钻尖深度与实际连通。',
                       '斜交管核对管径、相交轴线夹角、交点与端面的定位。螺旋扫掠件从路径和端面分别核对中径、线径、节距、圈数、旋向、端头相位及自由高度。',
                       '多实体斜接管段逐体回读轴线、端面及孔径，检查各接缝两侧的端面是否匹配。导出的路径草图换为细点画中心线，清除完全重叠的投影边。',
                       '逐项核对标注端点和源特征，检查漏标、重标及轮廓交叉。总尺寸放到同向尺寸组最外层，尺寸文字、尺寸线和引线错开轮廓与相邻标注。',
                       '未指定特殊标法时，核对倒角及圆角是否在技术要求中简明、准确、各出现一次，规格不同才区分部位。技术要求中的值须有图纸或模型证据。',
                       '孔阵列用实测孔心校核分度圆、数量、等分和角向位置。有偏心时表达分度圆中心偏置，或按明示基准标注整组坐标。总高沿轴向测量。',
                       '多圈孔可逐圈列分度圆、孔径和数量，给出共用起始方向。管壁径向孔按排核对距端面、孔径、数量、起始方向及通壁，区分轴向主孔。',
                       '法兰同径通孔可用一条孔组说明同时标出孔数、孔径与分度圆直径。分度圆细点画线对应全部孔心，避免直径引线穿越实体轮廓。',
                       '矩形孔组缺定位时，若模型端部与投影中的完整圆边相符，可用孔号和坐标表。孔位表含孔径时逐行核对孔径、基准、坐标及对应孔，省去同一孔径的重复引线。',
                       '等厚异形板核对内外轮廓、厚度、孔距和相互定位。方孔核对边长、居中与贯穿。两端半圆的连接板核对半径、同心和中心距，避免重复标由它们确定的总长。',
                       '多圆弧轮廓可用同一基准下的弧心坐标和半径表。重复孔窗可取一处定义，回读其余轮廓经旋转后的圆心、端点及半径。过渡圆角及孔窗终止方式写入技术要求。',
                       '连续多弧槽采用坐标表时，明确所用视图、坐标起点和上下侧对应关系，并核对相邻直段的切点和槽底深度。',
                       '有钣金展开图时核对成形与展开的比例和尺寸归属、折弯方向及展开轮廓。多处同规格折弯可合并说明，另附的展开交换文件回读单位、轮廓闭合及折弯线数量。',
                       '局部放大从原轮廓取证，核对范围代号和实际比例。同件多个槽须逐槽回读槽底直径、宽度和侧面角。',
                       '逐条核对说明和图签内容，移除占位、诊断、旧图签及其他零件信息，保留有来源的技术要求和必要的图纸标识。'),
        'exchange': ('原生图及 DWG、DXF 的尺寸逐项对应，核对类型、定义点、数值、位置和数量。检查自动添加的半径、直径前缀与文字替代是否重复。',
                     '把补绘前的全剖可见边逐条与 DWG/DXF 和最终 PDF 对照，核对孔口、台阶后缘、短端边及相交轮廓。单独检查剖面线和孔槽留空。',
                     '对断面标记核对两端短粗线沿同一剖切站位、箭头从短线外端同向引出、主视代号和断面标题成对，槽口方向与所示投射方向一致。',
                     '在最终页图放大检查剖切字母、角度圆弧和倾斜尺寸线，留出与邻近尺寸界线、管壁及剖面线的净距。文字重叠检查通过后仍需查这些位置。',
                     '旋转或重排视图后，用原生剖切箭头向量及视图变换核对最终箭头方向。',
                     '在成图逐视图检查中心线是否穿越视图之间的空白或逼近其他视图，检查端部与该视图轮廓的距离；过长或错属须返修。',
                     '用独立阅读器打开最终 PDF，检查文件解析错误、实际纸幅、比例、留白、裁切、标注遗漏、引线交叉、字形、线型和多余文字。导出有损则回到发生问题的阶段。'),
        'review': ('先凭最终图记录驱动尺寸、视图与起算面，再与模型核对各特征能否唯一还原。缺项指明所在视图及责任阶段。',
                   '区分只读图核对和实际重建。实操核验提交图上输入、新建实体重开实测以及端视与剖视回投比对的证据。',
                   '最终页图逐项核对尺寸归属、外置顺序、剖切符号和字形。缺项定位到出图环节，按修正后的实际文件重复回读。'),
    },
    'cad_to_sw': {
        'intake_review': ('核对目标页、零件、版次、单位和投影证据。',
                          '排除印章、题面、示意和邻件。目标无法确定时停在预检。'),
        'interpret': ('核对原生尺寸、显示值、单位、视图比例和目标特征的对应关系；两等径正交圆柱相交时，两圆直径与第三视图跨度及对角相贯线已确定三向包络；轮毂键槽区分槽宽 b 与孔底至槽底 d+t₂，全剖沉孔沿界线核对深度。',
                      '逐项核对孔位、孔径和深度或贯穿（明确标有「通孔」「贯穿」「THRU」或全剖连通两端面即视为贯穿证据）。关键数据缺失时明确待补的图页和位置。'),
        'classify_views': ('投影互相对应，实体轮廓闭合，中心线、图框和无关几何已排除。',
                           '用视图和明确标注核对内部结构，只看到孔口时不得自定孔深或终止方式。确认圆形是实体外轮廓还是孔，必要时核对第三视图和相贯线。'),
        'plan': ('建模原点、平面、轴、驱动尺寸和特征依赖逐项对应已验收的图纸证据。',
                 '审查特征次序和方向。关键尺寸或拓扑多解时退回责任环节或停下补证。'),
        'feature_checks': ('逐草图核对闭环、驱动尺寸、约束和自由度，定义重开后的检查。',
                           '核对孔方向、孔深和终止条件，以及预期实体数和可编辑特征树。'),
        'review': ('独立对照目标图的轮廓、孔和关键尺寸，对局部建模明确范围。',
                   '有 CAD 产物时重开验证实体、特征树和草图。仅有方案时列明待实测项，不将方案通过当作模型验收。'),
    },
}

# Rules are reused in the system prompt, the settings UI and the local execution report.
ACCEPTANCE_RULES = {
    'sw_to_cad': {
        'identity': '来源与配置：图纸与源零件/装配及配置一致，引用可重开，单位与纸幅明确。',
        'views': '投影与剖视：保留最少必要视图，核对视图对齐、投影法和剖切符号。全剖可见边与原生投影对应，移出断面与剖切站位对应。',
        'dimensions': '尺寸与定位：基准明确，轮廓、孔径、孔位、孔深或贯穿、台阶的大小和定位均有视图、来源及可编辑标注；核对漏标、重复与冲突。',
        'assembly': '装配表达：装配图的明细、序号、数量和配置一致，接口及装配关系明确；只有证实是零件图才可不适用。',
        'drafting': '机械制图与交换：核对预设图框、标题栏避让、图线、剖面线、中心线、标注净距、实际比例和有效留白。原生投影、DWG/DXF 和 PDF 按各自用途回读，图页只保留目标件所需内容。',
        'reconstruction': '独立读图与实操：仅凭最终图确定交付范围的形状、尺寸、方向和定位，再与源模型逐特征对照。实操须有新建模型重开复测和回投证据。',
        'manufacturing': '制造要求：本阶段只验收名义尺寸时记为不适用。任务要求制造信息时才逐项核对材料、公差、配合和表面要求的来源。',
    },
    'cad_to_sw': {
        'identity': '图纸来源：目标件、版次、单位、投影法和范围已核对，图框、印章等背景已排除，原生标注与视图无未解决冲突。',
        'definition': '重建依据：定位基准、轮廓、孔位、孔径、孔深或贯穿及隐蔽结构均有目标件证据，关键结构无多解。',
        'feature_tree': '原生特征：输出可编辑的有序特征树，关键驱动参数可追溯，特征依赖合理且无无效步骤。',
        'constraints': '草图约束：SolidWorks 重开后每张实体驱动草图完全定义；几何关系和驱动尺寸正确，无整体固定代替约束。',
        'roundtrip': '几何回读：保存重开后重建无错，复测外形、关键尺寸、孔、实体数与体积，对照目标件原图、投影和建模方案，检查无关几何。',
        'assembly': '装配约束：装配引用、实例数、配合定义和预期自由度通过核对；只有证实是单零件才可不适用。',
    },
}


def model_checkpoints(phases):
    steps = [INTAKE, READ, CLASSIFY]
    for key, label, _, _ in phases:
        steps.append((key, label, (steps[-1][0],)))
    steps.append(('report', '汇总候选方案', (steps[-1][0],)))
    return steps


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class CancelFile:
    def __init__(self, path):
        self.path = path

    def is_set(self):
        return self.path.is_file()


def interrupt_worker(path, error, cancelled):
    if not path.is_file():
        return
    record = json.loads(path.read_text(encoding='utf-8'))
    for row in record['steps']:
        if row['state'] == 'running':
            row.update(state='cancelled' if cancelled else 'failed', error=str(error), finished_at=utc_now())
            save_json(path, record)
            break


class Checkpoints:
    def __init__(self, folder, name, module, mode, stages, source, *, event=None, cancel=None):
        self.path = folder / name
        self.record = {'schema': 'mechanical-agent.workflow.v1', 'module': module, 'mode': mode, 'source': source,
                       'steps': [{'id': key, 'label': label, 'requires': list(deps), 'state': 'not_run'}
                                 for key, label, deps in stages]}
        self.rows = {row['id']: row for row in self.record['steps']}
        self.event = event
        self.cancel = cancel
        self.flush()

    def flush(self):
        save_json(self.path, self.record)

    def omit(self, key, reason):
        row = self.rows[key]
        self.check_ready(row)
        self.cancel_if_requested(row)
        row.update(state='skipped', summary=reason)
        self.flush()
        if self.event:
            self.event(row['label'], reason)

    def check_cancel(self):
        if self.cancel and self.cancel.is_set():
            raise WorkbenchError('任务已停止。')

    def check_ready(self, row):
        if row['state'] != 'not_run' or any(self.rows[key]['state'] not in {'complete', 'skipped'} for key in row['requires']):
            raise RuntimeError(f"步骤依赖尚未满足：{row['id']}")

    def retry_from(self, key):
        start = list(self.rows).index(key)
        for row in self.record['steps'][start:]:
            ident, label, requires = row['id'], row['label'], row['requires']
            row.clear()
            row.update(id=ident, label=label, requires=requires, state='not_run')
        self.flush()

    def cancel_if_requested(self, row):
        if self.cancel and self.cancel.is_set():
            row.update(state='cancelled', error='任务已停止。', finished_at=utc_now())
            self.flush()
            raise WorkbenchError(row['error'])

    @contextmanager
    def step(self, key, detail=''):
        row = self.rows[key]
        self.check_ready(row)
        self.cancel_if_requested(row)
        started = monotonic()
        row.update(state='running', started_at=utc_now())
        self.flush()
        if self.event:
            self.event(row['label'], detail)
        try:
            yield row
        except Exception as error:
            state = ('cancelled' if self.cancel and self.cancel.is_set() else
                     'blocked' if isinstance(error, WorkbenchError) else 'failed')
            row.update(state=state, error=str(error) if isinstance(error, WorkbenchError) else type(error).__name__)
            raise
        else:
            if row['state'] == 'running':
                row['state'] = 'complete'
        finally:
            row.update(finished_at=utc_now(), elapsed_ms=round((monotonic()-started)*1000))
            self.flush()
