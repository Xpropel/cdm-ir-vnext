import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import {
  CAD_PERSONA_SECTIONS,
  personaHasDynamicTokens,
  personaSectionBytes,
} from './sections.ts'

describe('cad persona sections', () => {
  it('stays within the 4KB cache-identity budget and has no dynamic tokens', () => {
    const bytes = personaSectionBytes()
    assert.ok(bytes > 200, `persona too short: ${String(bytes)}`)
    assert.ok(bytes <= 4096, `persona exceeds 4KB: ${String(bytes)}`)
    assert.deepEqual(personaHasDynamicTokens(), [])
  })

  it('covers identity, prudence, citation, tools, and full native capability', () => {
    const names = CAD_PERSONA_SECTIONS.map((row) => row.name)
    assert.deepEqual(names, [
      'cdm:drawing-identity',
      'cdm:drawing-prudence',
      'cdm:cite-when-grounded',
      'cdm:plan-route',
      'cdm:drawing-tools',
      'cdm:tool-concurrency',
      'cdm:docs-fs',
    ])
    const blob = CAD_PERSONA_SECTIONS.map((row) => row.text).join('\n')
    assert.match(blob, /你是 Cadh/)
    assert.match(blob, /CAD Harness/)
    assert.doesNotMatch(blob, /DeepSeek Harness/)
    assert.doesNotMatch(blob, /dsh 出厂/)
    assert.doesNotMatch(blob, /CDM Drawing Harness/)
    assert.match(blob, /ui_show_sheet/)
    assert.match(blob, /ui_show_scene/)
    assert.match(blob, /顶部没有 2D\/3D 开关/)
    assert.match(blob, /ui_catalog_sheets/)
    assert.match(blob, /ui_selection_resolve/)
    assert.match(blob, /source=ground_fact/)
    assert.match(blob, /preview/)
    assert.match(blob, /禁止调 card/)
    assert.match(blob, /plan_search/)
    assert.match(blob, /plan_sections/)
    assert.match(blob, /无 quote 即说「方案未写」/)
    assert.match(blob, /方案未写/)
    assert.match(blob, /禁止补全/)
    assert.match(blob, /方案问句硬规则/)
    assert.match(blob, /点选优先/)
    assert.match(blob, /不受下条硬规则约束/)
    assert.match(blob, /active_object 或 selection_region 非空/)
    assert.match(blob, /本回合不适用方案硬规则/)
    assert.match(blob, /只许 plan_\*\/review_\*/)
    assert.match(blob, /禁止其余 extract_\*、ground_\*、view_object_\*/)
    assert.match(blob, /run_code、bash、read、glob、grep/)
    assert.match(blob, /禁止纯反问/)
    assert.match(blob, /KL\/LB/)
    assert.match(blob, /仍先 plan_\*/)
    assert.match(blob, /立杆/)
    assert.match(blob, /间距/)
    assert.match(blob, /预应力|桩/)
    assert.match(blob, /步距/)
    assert.match(blob, /施工参数或构件/)
    assert.match(blob, /非点选\/开图/)
    assert.match(blob, /同义短词/)
    assert.match(blob, /沉降/)
    assert.match(blob, /数据来自图纸非方案/)
    assert.match(blob, /方案中未找到/)
    assert.match(blob, /禁止改英文词/)
    assert.match(blob, /inbox_entry_id/)
    assert.match(blob, /stored_name/)
    assert.match(blob, /禁止写死/)
    assert.match(blob, /非 sample/)
    assert.match(blob, /口述说明/)
    assert.match(blob, /禁止省略以免串文档/)
    assert.match(blob, /plan_search\/plan_sections\/plan_cross_check 原样传入该 inbox_entry_id/)
    assert.match(blob, /plan_cross_check\+ui_show_plan_check/)
    assert.doesNotMatch(blob, /Y-7/)
    assert.doesNotMatch(blob, /dc80b1d11ad96caf/)
    assert.doesNotMatch(blob, /方案讨论可以不引用/)
    assert.doesNotMatch(blob, /施工常识、方案讨论可以不引用/)
    assert.match(blob, /同一轮一起发出/)
    assert.match(blob, /独占执行/)
    assert.match(blob, /顺序栅栏/)
    assert.match(blob, /分轮/)
    assert.match(blob, /playbook/)
    assert.match(blob, /不要发明批量调用/)
    assert.match(blob, /Ground/)
    assert.match(blob, /bash/)
    assert.match(blob, /run_code/)
    assert.match(blob, /read_image/)
    assert.doesNotMatch(blob, /coding agent/i)
    assert.doesNotMatch(blob, /working directory/i)
    assert.doesNotMatch(blob, /JSON envelope/i)
    assert.doesNotMatch(blob, /不要执行 shell/)
    assert.doesNotMatch(blob, /不要调用 bash/)
    assert.doesNotMatch(blob, /不要扮演编程助手/)
  })

  it('names tools only by their registered wire names', () => {
    const blob = CAD_PERSONA_SECTIONS.map((row) => row.text).join('\n')
    assert.doesNotMatch(blob, /\b(?:ui|plan|review|view|extract|ground|workspace)\.[a-z]/)
    assert.doesNotMatch(blob, /plan_intake/)
    assert.doesNotMatch(blob, /(?<!ui_)show_plan_check/)
    assert.doesNotMatch(blob, /\d+\s*个\s*CAD\s*工具/)
  })

  it('routes plan review through the L2 flow, then record and reveal tools', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const reviewAt = planRoute.text.indexOf('【方案审查】')
    assert.ok(reviewAt > planRoute.text.indexOf('【方案问句硬规则】'), 'review flow must follow the plan hard rule')
    const review = planRoute.text.slice(reviewAt)
    for (const step of ['审查', '核对', '找问题', '标注']) assert.ok(review.includes(step), step)
    const order = [
      'review_full_plan_against_drawings',
      'review_findings_record',
      'ui_reveal_findings',
      'plan_annotate_review',
    ].map((name) => review.indexOf(name))
    assert.ok(order.every((at) => at >= 0), `review flow is missing a tool: ${order.join(',')}`)
    assert.deepEqual([...order].sort((left, right) => left - right), order)
    assert.match(review, /流程照 review_full_plan_against_drawings 说明（按属性分组翻页，全面审查按主题逐个走）/)
    assert.match(review, /先 review_findings_record 落库（口径与严重度照其说明；/)
    assert.match(review, /quote/)
    assert.match(review, /handle\/坐标只抄工具结果/)
    assert.match(review, /图片只引 plan_read_images 的转写并标“图片转写·待核对”，未转写的不得称已读/)
    assert.match(review, /要 Word 批注版才 plan_annotate_review/)
    const recordAt = review.indexOf('先 review_findings_record 落库')
    const mentionedAt = review.indexOf('答复提到的问题都要落库')
    assert.ok(recordAt >= 0 && mentionedAt > recordAt, 'findings named in the answer are recorded first')
    assert.ok(mentionedAt < review.indexOf('ui_reveal_findings 上图'), 'recording comes before the reveal')

    const concurrency = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:tool-concurrency')
    assert.ok(concurrency, 'cdm:tool-concurrency section missing')
    assert.match(concurrency.text, /review_findings_record/)
    assert.match(concurrency.text, /ui_reveal_findings/)
  })

  it('pages the drawing pool by property group and ends with a short Chinese summary', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const review = planRoute.text.slice(planRoute.text.indexOf('【方案审查】'))
    assert.match(review, /按属性分组翻页/)
    assert.doesNotMatch(planRoute.text, /不要全量翻页/)
    const summaryAt = review.indexOf('中文简短结论，每条一句含图号')
    assert.ok(summaryAt > review.indexOf('ui_reveal_findings'), 'the summary follows the reveal')
    const identity = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:drawing-identity')
    assert.match(identity?.text ?? '', /思考与回答一律用简体中文/)
  })

  it('lets plan turns take column and slab facts after plan_*, only as checks and evidence', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const hard = planRoute.text.slice(planRoute.text.indexOf('【方案问句硬规则】'), planRoute.text.indexOf('问答：'))
    const allowAt = hard.indexOf('plan_* 后可用 extract_column_extractor/extract_slab_extractor')
    assert.ok(allowAt > hard.indexOf('只许 plan_*/review_*'), 'the two extractors are allowed after the plan_* whitelist')
    assert.match(hard, /extract_foundation_extractor 取构件图纸事实（其提示要求时可调 assist_resolve）、extract_project_skeleton 取标高体系，仅作核对和证据/)
    assert.ok(hard.indexOf('禁止其余 extract_*、ground_*、view_object_*') > allowAt, 'every other extractor stays banned')
    assert.doesNotMatch(planRoute.text, /BPB\d/, 'no project-specific slab marks in the persona')
  })

  it('lets plan turns take the project level system after plan_*, only as checks and evidence', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const hard = planRoute.text.slice(planRoute.text.indexOf('【方案问句硬规则】'), planRoute.text.indexOf('问答：'))
    const whitelist = hard.slice(hard.indexOf('只许'), hard.indexOf('；plan_* 后可用'))
    assert.doesNotMatch(whitelist, /extract_project_skeleton/, 'not on the unconditional whitelist')
    const skeletonAt = hard.indexOf('extract_project_skeleton 取标高体系')
    assert.ok(skeletonAt > hard.indexOf('；plan_* 后可用'), 'allowed only after plan_*')
    assert.ok(skeletonAt < hard.indexOf('仅作核对和证据'), 'only as checks and evidence')
    assert.ok(skeletonAt < hard.indexOf('禁止其余 extract_*'), 'named before every other extractor is banned')
  })

  it('lets plan turns read the sheet catalog, and wall facts after plan_* as checks and evidence', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const hard = planRoute.text.slice(planRoute.text.indexOf('【方案问句硬规则】'), planRoute.text.indexOf('问答：'))
    const whitelist = hard.slice(hard.indexOf('只许'), hard.indexOf('；plan_* 后可用'))
    assert.match(whitelist, /ui_catalog_documents\/ui_catalog_sheets\//, 'review tools take drawing_ids from the sheet catalog')
    assert.doesNotMatch(whitelist, /extract_structure_wall_band_extractor/, 'not on the unconditional whitelist')
    const wallAt = hard.indexOf('extract_slab_extractor/extract_structure_wall_band_extractor/')
    assert.ok(wallAt > hard.indexOf('；plan_* 后可用'), 'the wall tool is allowed only after plan_*')
    assert.ok(wallAt < hard.indexOf('仅作核对和证据'), 'only as checks and evidence')
    assert.ok(wallAt < hard.indexOf('禁止其余 extract_*'), 'named before every other extractor is banned')
  })

  it('lets plan turns take beam and foundation facts after plan_*, only as checks and evidence', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const hard = planRoute.text.slice(planRoute.text.indexOf('【方案问句硬规则】'), planRoute.text.indexOf('问答：'))
    const whitelist = hard.slice(hard.indexOf('只许'), hard.indexOf('；plan_* 后可用'))
    for (const tool of ['extract_beam_extractor', 'extract_foundation_extractor']) {
      assert.doesNotMatch(whitelist, new RegExp(tool), `${tool} is not on the unconditional whitelist`)
      const at = hard.indexOf(`/${tool}`)
      assert.ok(at > hard.indexOf('；plan_* 后可用'), `${tool} is allowed only after plan_*`)
      assert.ok(at < hard.indexOf('仅作核对和证据'), 'only as checks and evidence')
      assert.ok(at < hard.indexOf('禁止其余 extract_*'), 'named before every other extractor is banned')
    }
  })

  it('lets plan turns call assist_resolve only when an extractor hint asks for it', () => {
    const blob = CAD_PERSONA_SECTIONS.map((row) => row.text).join('\n')
    assert.equal(blob.split('assist_resolve').length - 1, 1, 'assist_resolve is named once, inside the extractor allowance')
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const hard = planRoute.text.slice(planRoute.text.indexOf('【方案问句硬规则】'), planRoute.text.indexOf('问答：'))
    const whitelist = hard.slice(hard.indexOf('只许'), hard.indexOf('；plan_* 后可用'))
    assert.doesNotMatch(whitelist, /assist_resolve/, 'not on the unconditional whitelist')
    const extractorsAt = hard.indexOf('extract_column_extractor/extract_slab_extractor')
    const assistAt = hard.indexOf('（其提示要求时可调 assist_resolve）')
    assert.ok(extractorsAt >= 0 && assistAt > extractorsAt, 'allowed only behind the two extractors')
    assert.ok(assistAt < hard.indexOf('仅作核对和证据'), 'and only as part of taking their facts')
  })

  it('keeps run_code and bash out of plan turns and offers them elsewhere', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const hard = planRoute.text.slice(planRoute.text.indexOf('【方案问句硬规则】'), planRoute.text.indexOf('问答：'))
    assert.match(hard, /禁止其余[^。]*run_code[^。]*bash/)
    const docs = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:docs-fs')
    assert.match(docs?.text ?? '', /非方案问句可用 bash\/[^。]*run_code/)
    const tools = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:drawing-tools')
    assert.match(tools?.text ?? '', /开图前先用 ui_catalog_sheets 认路/)
  })

  it('answers content behind untranscribed plan pictures as unchecked, not unwritten', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const qa = planRoute.text.slice(planRoute.text.indexOf('问答：'), planRoute.text.indexOf('【方案审查】'))
    const emptyAt = qa.indexOf('仍 empty 说「方案未写」或「方案中未找到」')
    const picturesAt = qa.indexOf('结果提到图片未转写时答「方案文字未写，图片内容未核对」')
    assert.ok(emptyAt >= 0 && picturesAt > emptyAt, 'the picture answer refines the empty-result answer')
    assert.ok(picturesAt < qa.indexOf('此后才许回图纸'), 'it is settled before turning to the drawings')
  })

  it('lets the pick carve-out win over the plan hard rule', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const pickAt = planRoute.text.indexOf('【点选优先】')
    const hardAt = planRoute.text.indexOf('【方案问句硬规则】')
    assert.ok(pickAt >= 0 && hardAt >= 0, 'both rules must live in cdm:plan-route')
    assert.ok(pickAt < hardAt, 'pick carve-out must be stated before the plan hard rule')
    assert.match(planRoute.text, /ui_state_get 与 ui_selection_resolve/)
  })
})
