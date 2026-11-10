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
    assert.match(blob, /ui\.show_sheet/)
    assert.match(blob, /ui\.show_scene/)
    assert.match(blob, /顶部没有 2D\/3D 开关/)
    assert.match(blob, /ui\.catalog\.sheets/)
    assert.match(blob, /ui\.selection\.resolve/)
    assert.match(blob, /source=ground_fact/)
    assert.match(blob, /preview/)
    assert.match(blob, /禁止调 card/)
    assert.match(blob, /plan\.search/)
    assert.match(blob, /plan\.sections/)
    assert.match(blob, /无 quote 不作答/)
    assert.match(blob, /方案未写/)
    assert.match(blob, /禁止补全/)
    assert.match(blob, /方案问句硬规则/)
    assert.match(blob, /点选优先/)
    assert.match(blob, /不受下条硬规则约束/)
    assert.match(blob, /active_object 或 selection_region 非空/)
    assert.match(blob, /本回合不适用方案硬规则/)
    assert.match(blob, /只许 plan\.list/)
    assert.match(blob, /禁止 extract\.\*/)
    assert.match(blob, /bash、read、glob、grep/)
    assert.match(blob, /禁止纯反问/)
    assert.match(blob, /KL\/LB/)
    assert.match(blob, /仍先 plan\.\*/)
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

  it('lets the pick carve-out win over the plan hard rule', () => {
    const planRoute = CAD_PERSONA_SECTIONS.find((row) => row.name === 'cdm:plan-route')
    assert.ok(planRoute, 'cdm:plan-route section missing')
    const pickAt = planRoute.text.indexOf('【点选优先】')
    const hardAt = planRoute.text.indexOf('【方案问句硬规则】')
    assert.ok(pickAt >= 0 && hardAt >= 0, 'both rules must live in cdm:plan-route')
    assert.ok(pickAt < hardAt, 'pick carve-out must be stated before the plan hard rule')
    assert.match(planRoute.text, /ui\.state\.get 与 ui\.selection\.resolve/)
  })
})
