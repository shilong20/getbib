import fs from "node:fs/promises";

function normalize(text) {
  return (text || "")
    .toLowerCase()
    .replaceAll("\\_", "_")
    .replace(/[{}]/g, "")
    .replace(/[^a-z0-9]+/g, "");
}

function replaceBibKey(bib, key) {
  const trimmed = (bib || "").trim();
  if (!trimmed.startsWith("@")) return trimmed;
  return trimmed.replace(/(@\w+\s*\{\s*)([^,]+)/, `$1${key}`);
}

function patchBibField(bib, field, value) {
  const pattern = new RegExp(`(\\b${field}\\s*=\\s*)(\\{.*?\\}|".*?")`, "is");
  if (pattern.test(bib)) {
    return bib.replace(pattern, `$1{${value}}`);
  }
  const idx = bib.lastIndexOf("}");
  if (idx === -1) return bib;
  return `${bib.slice(0, idx)},\n  ${field} = {${value}}\n${bib.slice(idx)}`;
}

async function nodeFetchText(url, headers = {}) {
  const response = await fetch(url, {
    headers: { "User-Agent": "Mozilla/5.0 GetBib Skill", ...headers },
    redirect: "follow",
  });
  if (!response.ok) {
    throw new Error(`${response.status} ${response.statusText} ${url}`);
  }
  return await response.text();
}

async function fetchBibViaDoi(doi) {
  return await nodeFetchText(`https://doi.org/${doi}`, { Accept: "application/x-bibtex" });
}

async function sleep(ms) {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

async function retry(operation, label, attempts = 3) {
  let lastError = null;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      return await operation();
    } catch (error) {
      lastError = error;
      if (attempt < attempts) {
        await sleep(500 * attempt);
      }
    }
  }
  throw new Error(`${label}: ${lastError}`);
}

async function gotoSafe(page, url) {
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 });
}

async function fetchTextInPage(page, url) {
  return await page.evaluate(async (href) => {
    const response = await fetch(href, { credentials: "include" });
    return await response.text();
  }, url);
}

function extractPmlrBib(htmlText) {
  const match = htmlText.match(/<code[^>]+id="bibtex"[^>]*>([\s\S]*?)<\/code>/i);
  return match ? match[1].replaceAll("&amp;", "&").trim() : null;
}

function extractBibBlocks(text) {
  const blocks = [];
  const regex = /@(?:article|inproceedings|misc)\s*\{[\s\S]*?\n\}/gi;
  let match;
  while ((match = regex.exec(text)) !== null) {
    blocks.push(match[0].trim());
  }
  return blocks;
}

async function extractGithubBib(page, item) {
  const texts = await page.locator("pre, code").allTextContents();
  const candidates = texts.flatMap((text) => extractBibBlocks(text));
  const target = normalize(item.title);
  const exact = candidates.find((bib) => {
    const titleMatch = bib.match(/\btitle\s*=\s*[{\"](.+?)[}\"]\s*,?\s*$/im);
    return titleMatch && normalize(titleMatch[1]) === target;
  });
  if (exact) return exact;
  const sameKey = candidates.find((bib) => bib.includes(`{${item.key},`));
  if (sameKey) return sameKey;
  return `@misc{${item.key},\n  author = {Black Forest Labs},\n  title = {${item.title}},\n  year = {${item.year || "2024"}},\n  howpublished = {\\url{${item.url}}}\n}`;
}

async function fetchItemViaPlaywright(page, item) {
  const url = item.url;
  if (!url) {
    throw new Error(`missing url for ${item.key}`);
  }

  const host = new URL(url).host.toLowerCase();

  if (host.includes("doi.org")) {
    const doi = new URL(url).pathname.replace(/^\/+/, "");
    if (!doi) {
      throw new Error(`missing doi path for ${item.key}`);
    }
    return { method: "playwright:doi-direct", bib: await fetchBibViaDoi(doi) };
  }

  if (host.includes("dblp.org") || host.includes("dblp.dagstuhl.de")) {
    let resolved = url;
    try {
      await gotoSafe(page, url);
      resolved = page.url();
    } catch {}
    const bibUrl = resolved.endsWith(".html") ? `${resolved.slice(0, -5)}.bib` : `${resolved}.bib`;
    let pageError = null;
    try {
      const bib = (await retry(() => fetchTextInPage(page, bibUrl), `dblp page fetch failed for ${item.key}`)).trim();
      if (bib.startsWith("@")) return { method: "playwright:dblp-fetch", bib };
      pageError = new Error(`dblp page fetch returned non-bib content for ${item.key}`);
    } catch {}
    if (!pageError) {
      pageError = new Error(`dblp page fetch did not return bib for ${item.key}`);
    }
    let nodeError = null;
    try {
      return { method: "playwright:dblp-node", bib: await retry(() => nodeFetchText(bibUrl), `dblp node fetch failed for ${item.key}`) };
    } catch (error) {
      nodeError = error;
    }
    throw new Error(
      `dblp bib fetch failed for ${item.key}; bibUrl=${bibUrl}; pageError=${pageError}; nodeError=${nodeError}`,
    );
  }

  if (host.includes("openreview.net")) {
    await gotoSafe(page, url);
    const forumId = new URL(url).searchParams.get("id");
    const data = JSON.parse(await fetchTextInPage(page, `https://api2.openreview.net/notes?id=${forumId}`));
    const note = data.notes[0];
    let bib = note?.content?._bibtex?.value || "";
    const title = note?.content?.title?.value || "";
    const titleMatch = bib.match(/\btitle\s*=\s*[{\"](.+?)[}\"]\s*,?\s*$/im);
    if (bib && title && titleMatch && normalize(titleMatch[1]) !== normalize(title)) {
      bib = patchBibField(bib, "title", title);
    }
    if (!bib) {
      const authors = (note?.content?.authors?.value || []).join(" and ");
      const venue = note?.content?.venue?.value || "";
      const year = (venue.match(/(20\d{2})/) || [null, ""])[1];
      bib = `@inproceedings{${item.key},\n  title = {${title}},\n  author = {${authors}},\n  booktitle = {${venue}},\n  year = {${year}},\n  url = {${url}}\n}`;
    }
    return { method: "playwright:openreview", bib };
  }

  if (host.includes("arxiv.org")) {
    await gotoSafe(page, url);
    const arxivId = (page.url().match(/\/abs\/([0-9]+\.[0-9]+)/) || [null, null])[1];
    const title = await page.locator('meta[name="citation_title"]').getAttribute("content");
    const date = await page.locator('meta[name="citation_date"]').getAttribute("content").catch(() => null);
    const authors = await page
      .locator('meta[name="citation_author"]')
      .evaluateAll((nodes) => nodes.map((node) => node.getAttribute("content")).filter(Boolean));
    const year = (date || item.year || "").slice(0, 4);
    const bib = `@misc{${item.key},\n  title = {${title}},\n  author = {${authors.join(" and ")}},\n  year = {${year}},\n  eprint = {${arxivId}},\n  archivePrefix = {arXiv},\n  url = {${page.url()}}\n}`;
    return { method: "playwright:arxiv", bib };
  }

  if (host.includes("proceedings.mlr.press")) {
    try {
      await gotoSafe(page, url);
      const bib = (await page.locator("#bibtex").innerText()).trim();
      return { method: "playwright:pmlr", bib };
    } catch {}
    const htmlText = await nodeFetchText(url);
    const bib = extractPmlrBib(htmlText);
    if (bib) return { method: "playwright:pmlr-node", bib };
    throw new Error(`pmlr fallback failed for ${item.key}`);
  }

  if (host.includes("proceedings.neurips.cc")) {
    await gotoSafe(page, url);
    const bibHref = await page.locator('a:has-text("Bibtex"), a:has-text("BibTeX")').first().getAttribute("href");
    const bibUrl = new URL(bibHref, page.url()).toString();
    try {
      const bib = (await fetchTextInPage(page, bibUrl)).trim();
      if (bib.startsWith("@")) return { method: "playwright:neurips-fetch", bib };
    } catch {}
    return { method: "playwright:neurips-node", bib: await nodeFetchText(bibUrl) };
  }

  if (host.includes("ams.org")) {
    await gotoSafe(page, url);
    const doi = await page.locator('meta[name="citation_doi"]').getAttribute("content");
    return { method: "playwright:ams", bib: await fetchBibViaDoi(doi) };
  }

  if (host.includes("github.com")) {
    await gotoSafe(page, url);
    return { method: "playwright:github", bib: await extractGithubBib(page, item) };
  }

  if (host.includes("ieeexplore.ieee.org")) {
    await gotoSafe(page, url);
    const doi = await page.locator('meta[name="citation_doi"]').getAttribute("content").catch(() => null);
    if (doi) return { method: "playwright:ieee-doi", bib: await fetchBibViaDoi(doi) };
    throw new Error(`IEEE doi metadata missing for ${item.key}`);
  }

  await gotoSafe(page, url);
  const doi = await page.locator('meta[name="citation_doi"]').getAttribute("content").catch(() => null);
  if (doi) return { method: "playwright:generic-doi", bib: await fetchBibViaDoi(doi) };
  throw new Error(`doi metadata missing for ${item.key} from ${url}`);
}

async function main() {
  const inputPath = process.env.GETBIB_INPUT_JSON;
  const outputBib = process.env.GETBIB_OUTPUT_BIB;
  const outputJson = process.env.GETBIB_OUTPUT_JSON;
  if (!inputPath || !outputBib || !outputJson) {
    throw new Error("GETBIB_INPUT_JSON / GETBIB_OUTPUT_BIB / GETBIB_OUTPUT_JSON are required.");
  }

  const items = JSON.parse(await fs.readFile(inputPath, "utf8"));
  const { chromium } = await import("playwright");
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const results = [];
  const bibEntries = [];

  for (let index = 0; index < items.length; index += 1) {
    const item = items[index];
    const started = Date.now();
    try {
      const { method, bib } = await fetchItemViaPlaywright(page, item);
      const normalized = replaceBibKey(bib, item.key);
      results.push({
        key: item.key,
        title: item.title,
        url: item.url,
        method,
        ok: true,
        elapsed_s: Number(((Date.now() - started) / 1000).toFixed(2)),
        bib: normalized,
      });
      bibEntries.push(normalized.trim());
      console.log(`[playwright ${index + 1}/${items.length}] ${item.key} ok via ${method}`);
    } catch (error) {
      results.push({
        key: item.key,
        title: item.title,
        url: item.url,
        method: "",
        ok: false,
        elapsed_s: Number(((Date.now() - started) / 1000).toFixed(2)),
        error: String(error),
      });
      console.log(`[playwright ${index + 1}/${items.length}] ${item.key} FAIL ${error}`);
    }
  }

  await fs.writeFile(outputJson, JSON.stringify(results, null, 2), "utf8");
  await fs.writeFile(outputBib, `${bibEntries.join("\n\n").trim()}\n`, "utf8");
  await context.close();
  await browser.close();
}

await main();
