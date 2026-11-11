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
    assert.match(blob, /bash、read、glob、grep/)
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

  it('routes whole-plan review through record and reveal tools', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const reviewAt = planRoute.text.indexOf('【方案审查】')
    assert.ok(reviewAt > planRoute.text.indexOf('【方案问句硬规则】'), 'review flow must follow the plan hard rule')
    const review = planRoute.text.slice(reviewAt)
    for (const step of ['审查', '核对', '找问题', '标注']) assert.ok(review.includes(step), step)
    const order = [
      'ui_catalog_documents',
      'plan_read',
      'review_drawing_evidence_for_plan',
      'review_findings_record',
      'ui_reveal_findings',
      'plan_annotate_review',
    ].map((name) => review.indexOf(name))
    assert.ok(order.every((at) => at >= 0), `review flow is missing a tool: ${order.join(',')}`)
    assert.deepEqual([...order].sort((left, right) => left - right), order)
    assert.match(review, /plan_locate/)
    assert.match(review, /分页/)
    assert.match(review, /quote/)
    assert.match(review, /handle\/坐标只抄工具结果/)
    assert.match(review, /嵌入图片未转写，不得称已读/)
    assert.match(review, /要 Word 批注版才 plan_annotate_review/)

    const concurrency = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:tool-concurrency')
    assert.ok(concurrency, 'cdm:tool-concurrency section missing')
    assert.match(concurrency.text, /review_findings_record/)
    assert.match(concurrency.text, /ui_reveal_findings/)
  })

  it('keeps single-point review cheap and ends it with a short Chinese summary', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const review = planRoute.text.slice(planRoute.text.indexOf('【方案审查】'))
    assert.match(review, /plan_locate\/review_drawing_evidence_for_plan 取图号与 handle（单段\/单处先 plan_locate，不够再分页后者）/)
    assert.match(review, /不要全量翻页或 run_code 批量导出/)
    assert.match(review, /plan_read 分页读完（每页 limit≤50）/)
    const summaryAt = review.indexOf('中文简短结论，每条一句含图号')
    assert.ok(summaryAt > review.indexOf('ui_reveal_findings'), 'the summary follows the reveal')
    const identity = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:drawing-identity')
    assert.match(identity?.text ?? '', /思考与回答一律用中文/)
  })

  it('lets plan turns take column and slab facts after plan_*, only as checks and evidence', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const hard = planRoute.text.slice(planRoute.text.indexOf('【方案问句硬规则】'), planRoute.text.indexOf('问答：'))
    const allowAt = hard.indexOf('plan_* 后可用 extract_column_extractor/extract_slab_extractor')
    assert.ok(allowAt > hard.indexOf('只许 plan_*/review_*'), 'the two extractors are allowed after the plan_* whitelist')
    assert.match(hard, /取柱\/板图纸事实与 fact_ref，仅作核对和证据/)
    assert.ok(hard.indexOf('禁止其余 extract_*、ground_*、view_object_*') > allowAt, 'every other extractor stays banned')
    const review = planRoute.text.slice(planRoute.text.indexOf('【方案审查】'))
    const citeAt = review.indexOf('柱、板区格、编号板（如筏板）用柱/板提取器取 fact_ref 写进 evidence，按出现的图各写一项')
    assert.ok(citeAt > 0 && citeAt < review.indexOf('review_findings_record'), 'column and slab refs are taken before recording')
    assert.match(review, /图号\+handle\/fact_ref/)
    assert.doesNotMatch(planRoute.text, /BPB\d/, 'no project-specific slab marks in the persona')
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
