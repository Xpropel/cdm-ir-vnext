/**
 * GFM mdast grammar shared by the streaming incremental parser and the
 * settled one-shot render. Math/CJK extensions stay upstream-only; this
 * drawer port needs bold/lists/code/headings without the KaTeX stack.
 */

import type { Root } from "mdast";
import { fromMarkdown } from "mdast-util-from-markdown";
import { gfmFromMarkdown } from "mdast-util-gfm";
import { gfm } from "micromark-extension-gfm";

export function parseGfm(text: string): Root {
  return fromMarkdown(text, {
    extensions: [gfm()],
    mdastExtensions: [gfmFromMarkdown()],
  });
}

export const parseGfmWithMath = parseGfm;
