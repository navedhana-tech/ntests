// Requirements from a file: the text of a Word, PDF, Markdown or plain text file, read here on this computer.

/** The text of a .docx, .pdf, .md or .txt file, at most 20,000 characters as the Project manager takes. */
export async function readRequirements(file: File): Promise<string> {
  const ending = file.name.toLowerCase().split(".").pop() ?? "";
  if (file.size > 20 * 1024 * 1024) throw new Error("That file is over 20 MB.");
  let text: string;
  if (ending === "docx") {
    const mammoth = await import("mammoth");
    text = (await mammoth.extractRawText({ arrayBuffer: await file.arrayBuffer() })).value;
  } else if (ending === "pdf") {
    const pdfjs = await import("pdfjs-dist");
    pdfjs.GlobalWorkerOptions.workerSrc = (await import("pdfjs-dist/build/pdf.worker.min.mjs?url")).default;
    const pdf = await pdfjs.getDocument({ data: new Uint8Array(await file.arrayBuffer()) }).promise;
    const pages: string[] = [];
    for (let n = 1; n <= pdf.numPages; n++) {
      const content = await (await pdf.getPage(n)).getTextContent();
      // A line ends where pdf.js says so; items on one line are joined with a space
      pages.push(content.items.map((i) => ("str" in i ? i.str + (i.hasEOL ? "\n" : " ") : "")).join(""));
    }
    text = pages.join("\n");
  } else if (["txt", "md", "markdown", "csv"].includes(ending)) {
    text = await file.text();
  } else if (ending === "doc") {
    throw new Error("Old Word files (.doc) can't be read: save it as .docx and try again.");
  } else {
    throw new Error("Pick a Word (.docx), PDF, Markdown or text file.");
  }
  text = text.replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  if (!text) throw new Error(`${file.name} has no text in it${ending === "pdf" ? ": a scanned PDF is pictures only" : ""}.`);
  return text.slice(0, 20000);
}
