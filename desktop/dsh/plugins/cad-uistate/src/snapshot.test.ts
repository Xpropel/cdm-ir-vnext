import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { UI_STATE_CONTEXT_NAME, describeActiveObject, renderUiStateSnapshot } from './snapshot.ts'

const PICKED = {
  drawing_id: 'B03',
  view_mode: '2d',
  sheet_title: '结构设计总说明(一)',
  active_object: {
    object_id: 'cad-entity:B03:53D7F',
    drawing_id: 'B03',
    handle: '53D7F',
    kind: 'stroke',
    label: '3',
    bbox: [-132362.78, -12374.31, -132362.78, 1575.95],
  },
  selection_region: null,
}

describe('describeActiveObject', () => {
  it('leads with the handle and keeps the bbox unrounded', () => {
    assert.equal(
      describeActiveObject(PICKED.active_object),
      'handle=53D7F drawing_id=B03 kind=stroke label=3 bbox=-132362.78,-12374.31,-132362.78,1575.95',
    )
  })

  it('drops a bbox that is not four finite numbers', () => {
    assert.equal(
      describeActiveObject({ handle: '53D7F', bbox: [1, 2, 3] }),
      'handle=53D7F',
    )
    assert.equal(
      describeActiveObject({ handle: '53D7F', bbox: [1, 2, 3, 'x'] }),
      'handle=53D7F',
    )
  })

  it('carries the 3D identifiers when a scene object is picked', () => {
    assert.equal(
      describeActiveObject({ kind: 'building_object', building_object_ids: ['bo-77'] }),
      'kind=building_object building_object_id=bo-77',
    )
  })

  it('has nothing to say about an empty selection', () => {
    assert.equal(describeActiveObject(null), '')
    assert.equal(describeActiveObject({}), '')
  })
})

describe('renderUiStateSnapshot', () => {
  it('names the picked object and forbids asking the user back', () => {
    const snapshot = renderUiStateSnapshot(PICKED)
    assert.match(snapshot, /drawing_id=B03（结构设计总说明\(一\)）/)
    assert.match(snapshot, /已点选图元：handle=53D7F/)
    assert.match(snapshot, /禁止反问用户指的是哪一个/)
    assert.match(snapshot, /ui\.selection\.resolve/)
    assert.match(snapshot, /不要调 view\.object\.card/)
  })

  it('forbids inventing parameters when nothing is picked', () => {
    const snapshot = renderUiStateSnapshot({ ...PICKED, active_object: null })
    assert.match(snapshot, /当前没有点选任何图元/)
    assert.match(snapshot, /请先在图上点选/)
    assert.match(snapshot, /禁止给出轴号、方向、定位坐标、间距/)
    assert.match(snapshot, /禁止改用整张轴网/)
    assert.doesNotMatch(snapshot, /已点选图元/)
  })

  it('states a marquee selection as its own line', () => {
    const snapshot = renderUiStateSnapshot({
      ...PICKED,
      active_object: null,
      selection_region: { drawing_id: 'B03', bbox: [0, 0, 10, 10], object_count: 4 },
    })
    assert.match(snapshot, /已框选区域：drawing_id=B03 bbox=0,0,10,10 object_count=4/)
    assert.doesNotMatch(snapshot, /当前没有点选任何图元/)
  })

  it('keeps plan questions on the plan route either way', () => {
    for (const state of [PICKED, { ...PICKED, active_object: null }]) {
      assert.match(renderUiStateSnapshot(state), /仍按方案硬规则走 plan\.\*/)
    }
  })

  it('contributes nothing when the canvas state is unreadable', () => {
    assert.equal(renderUiStateSnapshot(null), '')
  })

  it('is attributed under a stable context name', () => {
    assert.equal(UI_STATE_CONTEXT_NAME, 'cdm:canvas-state')
  })
})
