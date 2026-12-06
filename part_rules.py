"""Feature-based routing and paired work/review prompts for simple CAD parts."""

from collections import Counter
from dataclasses import dataclass
from math import isclose


@dataclass(frozen=True)
class Family:
    label: str
    clue: str
    drawing_plan: str
    drawing_check: str
    model_plan: str
    model_check: str


FAMILIES = {
    'plate': Family('等厚板与垫片', '宽面轮廓沿厚度连续，有时带通孔或直槽、弧槽',
        '宽面标轮廓和孔槽定位，侧面标厚度。已核对矩形轮廓和全部贯穿孔时采用这两幅图，孔位可用同一左下基准列表。遇到局部厚度变化或隐藏结构时选必要剖视。',
        '回读长、宽、厚和孔径，逐项确认孔号、同一基准下的孔心坐标及贯穿说明。检查真实成图文字与轮廓避让。弧槽应有圆心、半径、宽、角向端点与终止条件。',
        '先用侧视或剖切验证等厚和终止条件。外轮廓与共面、互不相交的通孔内环可一次拉伸。需要独立编辑的孔或不同终止条件分别建特征。',
        '重开后比对两宽面、厚度、孔槽数量、孔心及贯穿或深度。对盲槽或阶孔重新检查等厚板路线的适用性。'),
    'revolved': Family('轴、套与同轴回转件', '主体沿同一轴回转，可能有台肩、主孔、外沟槽或键槽',
        '沿键槽开口投影，轴线水平的主视图交代各级外径、轴向长度和槽位。键槽宽度、槽底或扁位需要横截面时加移出断面。同轴实心且无径向特征的阶梯轴，经轮廓与全部实体面核对后可用一幅水平主视。有内孔或内台肩时评估过轴剖视。',
        '逐站复核轴径、孔径、长度、肩位、槽宽槽深、圆角倒角。键槽核对长宽、轴向起点和槽底尺寸。孔圈核对中心、半径和角向起点。',
        '以轴线和端面为基准，将同轴台阶、内孔及环槽合成一条半剖材料轮廓并回转。键槽、扁位、横孔等另按方向及终止建立。',
        '核对主轴同轴关系、端部、每级直径和轴向站位。键槽按真实断面回读。核对槽底尺寸从轴心还是外圆量起。'),
    'disc': Family('盘盖、轮盘与法兰', '盘面宽、轴向较短，有主外圆和端面，可能有同轴台阶或安装孔圈',
        '端视定位外形及圆周特征，按结构配侧视或剖视。斜凸台取包含其实际轴线的剖面，标轴向高度、相对盘面法线的倾角、轴线与盘面交点和孔终止面。'
        '薄的等厚同轴垫圈可用单一端面标内外径和厚度。轮辐件可配轴向剖视，选轮辐之间的剖切面，分别表达轮缘截面和轮毂键槽。',
        '核对外径、厚度、孔径、台阶深度及安装孔位置。孔圈复测数量、直径、分度圆和首孔角度。带轮从同一端面逐槽核对轴向位置、槽深、槽底宽和夹角，有等距证据才标等距。',
        '等厚盘用外环与通孔内环一次拉伸。有同轴台阶或孔深变化时优先回转半剖材料轮廓。确有均布证据时用种子孔和圆周阵列。',
        '保存重开复测两端面、同轴台阶和每个孔的中心、直径与终止，确认阵列种子、分度及例外孔；全剖沉孔沿界线核对深度与法兰厚，轮毂键槽区分槽宽 b 与孔最远侧至槽底 d+t₂。'),
    'prismatic': Family('棱柱、台阶块与斜面块', '以平面轮廓拉伸或切除为主，可能有多级平台、缺口或斜面',
        '主视优先显示台阶最多的方向，结合能定位深度和斜面的视图。不显示真实形状的斜面用辅助投影或可核对尺寸定义。',
        '逐级查横向宽、竖向高、深度、切口位置及斜面端点或角度。包络尺寸与局部尺寸须对应实际端点。',
        '先从共用基准拉伸基体，按来源以相交基准面、台阶高度、切入方向和深度建立特征。',
        '比对各高度站、每个台阶的材料侧和角向。沿每个切除方向回读终止面，对照独立正投影。'),
    'support': Family('叉架、支架与带耳座体', '安装面与凸耳、立壁、筋或不同方向的孔相连',
        '主视显示安装面与耳或凸台的关系，底座平面图定位安装孔。两孔轴线共面时试用同一剖面显示两孔终止，并避开加强筋纵向剖切。各视图分别承担安装面、孔系或连接处的标注。确认横孔直径和中心高、叉口宽深及左右筋独立定位。',
        '核对底座厚度、耳宽及中心高、孔轴间关系、筋厚和两侧筋端边界。两处筋分别核对斜率及端点，有对称证据时共用标注。',
        '先建立安装面和基体，再建立立壁或耳座、筋及各方向孔。同厚同向、各自能与基体相接的筋可合并拉伸，分别保留两侧驱动尺寸。明确孔起始面、中心高和切入方向。',
        '重开后由安装基准复测孔轴、耳高、支撑筋厚度及连接体数。检查沉孔或横孔是否切穿非目标壁。'),
    'intersection': Family('相贯与求交体', '交叉轴线、相贯边界或多个曲面决定外形',
        '同时表达各母体的轴线、夹角、偏移和截面。选择能区分母体外圆、孔口及相贯轮廓的独立视图。在圆形投影绘制母体中心线。',
        '沿各轴核对母体尺寸、轴夹角、偏移和真实相贯轮廓。确认圆视图中心线通过实测圆心并适度伸出，且相贯线与加工边界清楚可辨。',
        '用各母体的截面、相对轴向和投影辨别并集、求交或去料。通过原点关系和各视图的实体材料侧锁定布尔方式。',
        '独立对照圆视图与相贯视图，重开复测轴角、轴位置、体积、实体数及求交后的极值。'),
    'shell': Family('箱体、薄壁壳与内腔件', '抽壳、薄壁拉伸、开口、加厚或壁厚截面',
        '沿无遮挡的安装面方向定位安装孔，必要时选底视。过开口和腔底剖切，表达内外轮廓、壁厚和底厚。斜接口的横向宽度或轮廓无正投影证据时，从已核对的斜边作正对斜面的辅助视图。三通优先试过两条轴线的共面剖视，核对三个端口与内部交线。',
        '分别核对侧壁、底面、口沿和筋处厚度及变厚区。检查辅助视图正对接口平面，并核对接口宽度与剖视的厚度、倾角和根部终止。检查剖面线落在材料上且截面与开口对得上。',
        '查清开口面、内外尺寸、加厚方向和腔体终止。已证明贯穿同一底板的安装孔可并入底板拉伸。相贯管须核对交汇处的去料边界和全部孔道连通性。',
        '读回多个截面实测壁厚和底厚、开口朝向与腔体连通性。防止内腔被封闭、穿底或错侧加厚。'),
    'formed': Family('折弯与钣金件', '钣金基体、边线法兰、折弯或展开特征',
        '成形视图标注板厚、内弯半径、折弯角、方向和孔距。任务需要展开时核对展开依据与成形图对应关系。',
        '查孔槽属于折弯前还是折弯后的几何位置，核对展开轮廓、折弯线、方向以及内外侧尺寸的基准。',
        '从有尺寸的基板建立钣金，逐弯核对方向、半径、角度、测量侧及折弯顺序。展开缺参数时标明证据缺项。',
        '重开核对厚度、各法兰角度、弯曲区半径和成形包络。输出展开前逐孔对位并核对原图的展开参数。'),
    'path': Family('扫掠、弯杆与螺旋件', '独立路径、截面、螺旋轴或端部过渡构成形体',
        '用必要投影或截面表达路径、截面、空间方向、弯曲半径和端部。螺旋另核对节距、有效圈数、旋向及端部。',
        '检查截面与中心路径一一对应，尺寸可确定平面或空间路径。螺旋区分中径、外径和线径。',
        '先建路径、端点与相切约束，再建立垂直截面与路径穿透关系。螺旋按已读节距、轴、旋向和起点建模。',
        '重开查路径连接性、端点位置、截面方向及端部形状。检查螺旋节距、圈数和旋向，留意扫掠自交。'),
    'surface': Family('放样、曲面与自由外形件', '曲面、导线、不同截面及加厚或缝合控制形状',
        '保留关键截面和基准站位，表达截面间距、外形变化和开口。有自由曲面时记录原生数据或等价定义缺项。',
        '检查截面方向、站位、导线与圆滑过渡能否由源定义复现。仅有图面外轮廓时保留自由形状未验证。',
        '依次重建各站截面、对应起始点及导向约束，再处理缝合或加厚。关键导线或截面缺失时返回取证阶段。',
        '对照截面位置、关键轮廓、连续性、开口和实体数。通过单个包络或体积仍需查各站轮廓。'),
    'pattern': Family('阵列与对称特征', '有镜像、圆周或线性阵列，也可能由独立几何构成规则重复',
        '查明基准、首件、重复数量、节距或分度圆、起始角及例外件。只对实测一致的特征共用引注。',
        '逐件核对数量与定位，检查首角、方向、漏位和异径，识别是整周等分还是局部阵列。',
        '先用明确坐标建种子特征，按图指定方向、间距、轴和数量。重复几何有差异时分组，不自动补齐缺位。',
        '逐实例回读位置和尺寸。对照图中异径、漏位、镜像方向以及首件和末件位置。'),
    'thread': Family('有依据的螺纹特征', '原图有螺纹代号或原生模型含螺纹特征',
        '查原生孔向导或螺纹特征的标准、公称代号、螺距、旋向和有效长度，按标准绘制牙顶牙底。底孔直径与公称直径分别取证。',
        '核对代号、内外牙位置及起止。实际打印检查粗细实线及剖面线终止位置。牙型、螺距或公差依据冲突时记录待核项。',
        '识别标注所限定的螺纹和底孔。仅从可追溯数据建立牙型、螺距、旋向和长度。',
        '核对相邻台肩和终止面、实际牙段与螺距。无法建立定义时记录原生建模的具体限制。'),
    'multibody': Family('多实体零件', '单个原生文件里含两个以上相互独立的实体',
        '逐实体关联视图、尺寸与相对位置。合理使用附图或按任务拆分，避免相互遮挡导致漏标。',
        '核对实体数、每个实体特征、相对定位与必要间隙。勿把多个实体当作一块轮廓或按装配 BOM 推定身份。',
        '明确每个实体的功能、合并或保留条件和相对基准。各操作指定目标实体。',
        '逐实体核对体积、包络及相对坐标，检查多做、漏做及意外合并或切到相邻体。'),
}

def disc_axis(geometry, exterior, plane_pairs):
    spans = geometry.get('envelope_mm') or ()
    if geometry['body_count'] != 1 or len(spans) != 3:
        return None
    for cylinder in sorted(exterior, key=lambda row: row['diameter_mm'], reverse=True):
        diameter = cylinder['diameter_mm']
        axis = max(range(3), key=lambda i: abs(cylinder['direction'][i]))
        if (abs(cylinder['direction'][axis]) < .999999 or spans[axis] > .5 * diameter
                or any(not isclose(span, diameter, abs_tol=.02, rel_tol=0)
                       for i, span in enumerate(spans) if i != axis)):
            continue
        if any(abs(plane['direction'][axis]) > .999999
               and plane['total_area_mm2'] >= .25 * diameter ** 2 for plane in plane_pairs):
            return axis, diameter
    return None


def classify_part(geometry, signals):
    """Return candidate profiles with supporting native observations."""
    profiles = []
    types = signals.get('feature_types', {})
    surfaces = signals.get('surfaces', {})
    cylinders = signals.get('cylinders', ())
    inside = [row for row in cylinders if row['interior']]
    exterior = [row for row in cylinders if not row['interior']]
    native = lambda names: '原生特征 ' + '、'.join(sorted(set(types) & names))

    def add(key, detail):
        profiles.append({'id': key, 'basis': detail})

    if not geometry.get('body_count'):
        return profiles

    revolved = {'Revolution', 'Revolve', 'RevolutionThin', 'RevThin'}
    formed = {'SheetMetal', 'SMBaseFlange', 'EdgeFlange', 'SketchedBend', 'UnFold', 'Fold'}
    shell = {'Shell', 'ExtruThin', 'BossThin', 'Thicken'}
    path = {'Sweep', 'SweepCut', 'SweepThin', 'CutSweep', 'Helix', 'WeldMemberFeat'}
    freeform = {'Blend', 'Loft', 'LoftCut', 'Boundary', 'BoundaryBoss', 'BoundaryCut',
                'SewRefSurface', 'Deform', 'TrimRefSurface'}
    spans = sorted(geometry.get('envelope_mm') or ())
    axes = Counter(tuple(row['direction']) for row in inside)
    coaxial = Counter((tuple(row['direction']), tuple(row['axis_origin_mm'])) for row in exterior)
    parallel_planes = signals.get('plane_pairs') or ()

    if set(types) & formed:
        add('formed', native(formed))
    if set(types) & freeform:
        add('surface', native(freeform))
    if set(types) & shell:
        add('shell', native(shell))
    if set(types) & path:
        add('path', native(path))
    disc = disc_axis(geometry, exterior, parallel_planes) if not profiles else None
    if disc:
        axis, diameter = disc
        add('disc', f'主外圆 Ø{diameter:g} mm 与两个径向包络吻合，轴向短且有宽端面佐证（轴向 {"XYZ"[axis]}）')
    elif set(types) & revolved or max(coaxial.values(), default=0) >= 2:
        add('revolved', native(revolved) if set(types) & revolved else '回读到同轴的多个不同外圆柱直径')
    if not profiles and signals.get('faces_sampled') and set(surfaces) == {'cylinder'} and len(exterior) >= 2:
        if len({tuple(row['direction']) for row in exterior}) > 1:
            add('intersection', '实体外表面由多方向圆柱面围成，需核对各母体和布尔关系')
    if not profiles and (types.get('Rib') or (len(axes) > 1 and surfaces.get('plane'))):
        add('support', '原生筋或多个方向的内圆柱与平面并存')
    if (not profiles and len(spans) == 3 and spans[0] <= .28 * spans[1] and parallel_planes
            and parallel_planes[0]['total_area_mm2'] >= .8 * spans[1] * spans[2]):
        add('plate', '薄向包络及成对宽面支持板件候选，仍需核对各区厚度和孔槽终止')
    if not profiles and signals.get('faces_sampled') and set(surfaces) <= {'plane', 'cylinder', 'cone', 'torus'}:
        add('prismatic', '现有主体表面以平面及解析曲面为主，需用投影核对台阶与轮廓')
    if not profiles and surfaces:
        add('surface', '回读到非平面或非基本解析的外形面，需核对样条或控制截面')

    patterns = {key for key in types if 'Pattern' in key or key == 'MirrorSolid'}
    if patterns:
        add('pattern', native(patterns))
    threads = {key for key in types if 'Thread' in key}
    wizard_threads = signals.get('hole_wizard_threads', ())
    if wizard_threads:
        add('thread', '原生孔向导 ' + '、'.join(wizard_threads))
    elif threads:
        add('thread', native(threads))
    if geometry['body_count'] > 1:
        add('multibody', f"原生零件含 {geometry['body_count']} 个实体")
    return profiles


def read_family_prompt():
    choices = '；'.join(f'{key}（{family.label}，{family.clue}）' for key, family in FAMILIES.items())
    return ('结合跨视图轮廓、剖面和原图标注辨别以下类别。先识别主体，再标明确实存在的附加特征，'
            '允许复合特征。标注只支持部分形体时列出待确认项。' + choices + '。')


def family_stage(module, stage, profiles):
    rules = [FAMILIES[row['id']] for row in profiles if row['id'] in FAMILIES]
    if not rules:
        return '', ()
    scope = 'drawing' if module == 'sw_to_cad' else 'model'
    action = ' 按当前阶段落实以下零件类别规则。' + ' '.join(
        f'「{rule.label}」{getattr(rule, scope + "_plan")}' for rule in rules)
    verify = ' '.join(f'「{rule.label}」{getattr(rule, scope + "_check")}' for rule in rules)
    boundary = {
        'interpret': '本阶段核对上述项目的来源、可取证范围及未测项。',
        'classify_views': '本阶段用独立视图及剖面核对类别，标出图纸剩余歧义。',
        'plan': '本阶段列出草图数、实体特征数及各特征的基准和终止。仅在尺寸可独立核对且编辑意图等价时合并步骤。',
        'layout': '本阶段列出每幅视图或断面独有的形状和尺寸信息。去掉一幅会失去定位、深度或方向证据时予以保留。',
        'annotation': '本阶段记录每项对应的尺寸对象、所在视图和定位基准。',
        'feature_checks': '本阶段查每个驱动草图、特征终止条件和独立回读办法。',
        'exchange': '本阶段逐格式核对类别所需尺寸和视图，实查最终图页。',
        'review': '本阶段按类别独立复查，已执行附实测证据，待执行列具体验证方法。',
    }.get(stage, '本阶段核对目标件和证据范围。')
    return action, (boundary + verify,)


def nominal_scope(module):
    if module == 'sw_to_cad':
        return (' 本阶段默认名义尺寸出图。只新增原模型可追溯的大小、定位与方向尺寸、必要的视图标记及图签。'
                ' 公差、配合、粗糙度、摩擦、材料和工艺默认排除在成图标注和验收之外。用户明确扩大范围时才另行取证。'
                ' 先对已配置的横、竖图框试排，保护图签及有效绘图区，复核图纸比例、实际打印比例、留白、遮挡和无关文字。')
    return (' 本阶段按已核对的名义尺寸驱动建模。单页里的印章、题面答案和渲染图只作阅读辅助。'
            ' 若缺少能确定轮廓、定位、孔深、方向或布尔关系的关键证据，记录缺项并停在当前责任阶段。')


def nominal_dimension_audit(bores, cylinders, reference_dimensions, cad_dimensions, *, tabulated_diameters=()):
    """Find dimension gaps and retain unresolved interior cylinders for visual review."""
    diameter_values = [float(value) for _, kind, value, _ in reference_dimensions if kind == 'diameter']
    diameter_values.extend(tabulated_diameters)
    diameter_values.extend(float(row['value_mm']) for row in cad_dimensions
                           if (row['kind'] in {'diameter', 'diameter_between'} or row.get('role') in
                               {'disc_recess_diameter', 'angled_hole_diameter', 'angled_recess_diameter',
                                'hollow_bore_diameter', 'hollow_thread', 'pedestal_main_bore_diameter',
                                'pedestal_cross_bore_diameter'})
                           and row.get('role') not in {'outer_diameter', 'pitch_circle', 'intersection_diameter'})
    def missing(diameter):
        return not any(isclose(diameter, value, abs_tol=.002, rel_tol=0) for value in diameter_values)

    gaps = []
    for group in bores:
        for segment in group['segments']:
            diameter = round(segment['radius_m'] * 2000, 6)
            if not missing(diameter):
                continue
            gaps.append({'diameter_mm': diameter, 'axis_component': group['axis'],
                         'axis_origin_mm': [round(value * 1000, 4) for value in group['center_m']],
                         'face': segment['face']})
    shown_arcs = [2*row['value_mm'] for row in cad_dimensions if row.get('role') in ('radial_ear_root','pedestal_base_fillet')]
    partial = [row for row in cylinders if row['interior'] and missing(row['diameter_mm'])
               and not any(isclose(row['diameter_mm'], value, abs_tol=.002) for value in shown_arcs)
               and not any(isclose(row['diameter_mm'], gap['diameter_mm'], abs_tol=.002, rel_tol=0)
                           and row['axis_origin_mm'] == gap['axis_origin_mm'] for gap in gaps)]
    return {'missing_bore_diameters': gaps, 'unresolved_interior_cylinders': partial,
            'scope': '按数值初查完整孔段；局部内圆柱可能是孔、槽或曲面连接。仍须核对标注归属、定位、数量和终止方式。'}
