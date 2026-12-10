/** How ntests works, in a page: what it is, the words it uses, and where each kind of user starts. */
import { Button, Modal } from "./ui";
import { VIEWS, type ViewAs } from "./viewAs";

const WORDS: [string, string][] = [
  ["Client", "One website you test. Each has its own page: its status, plan, bugs and report."],
  ["Team", "The AI testers. Each has one job: the Site analyst maps the site, the Functional tester runs test cases, specialists check accessibility, speed, look, security, browsers, phones and languages."],
  ["Project manager", "The AI lead who reads a client's requirements, plans who tests what, and reports back requirement by requirement. Nothing runs until you sign the plan off."],
  ["Work order", "One job for one tester on one client, like \"map the site\". You can watch it live, talk to the tester, and stop it."],
  ["Pipeline", "Testers in order, passing the job along, started by hand or on a schedule (every night, each weekday)."],
  ["Bug ticket", "Something a tester found, with its evidence. You decide: a bug, not a bug, or fixed."],
  ["Release gate", "The verdict on a build: Go, Go with risks or No-go, from the requirements, bugs, regressions and flaky tests."],
  ["What was tested", "Each kind of testing, whether it was done, and what it found, so gaps are visible."],
];

const START: Record<ViewAs, string[]> = {
  client: ["Home shows whether each site can be released.", "Open a site: its Overview says what stops a release and what was tested.", "Download the report to share it."],
  manager: ["Add a client with its address.", "Paste its requirements on the Requirements tab; read the plan and sign it off.", "Home and the Inbox show what waits on you; the Live office shows who is busy."],
  developer: ["Home lists the bugs to fix, most severe first, and the work orders.", "Open a bug for its page, evidence and the tester that found it; open a work order for its live log.", "Run ntests from CI and let the release gate pass or stop the build."],
};

export function Guide({ viewAs, onClose }: { viewAs: ViewAs; onClose: () => void }) {
  return (
    <Modal title="How ntests works" onClose={onClose} wide footer={<Button kind="primary" onClick={onClose}>Got it</Button>}>
      <div className="guide">
        <p>ntests is a testing company staffed by AI agents. You point it at a website; the team learns it, tests it like QA engineers,
          files what breaks, and tells you whether a build can ship. Web sites today; Android, iOS and desktop apps later.</p>
        <h3>Where to start as a {VIEWS[viewAs].label.toLowerCase()}</h3>
        <ol className="guide-steps">{START[viewAs].map((s) => <li key={s}>{s}</li>)}</ol>
        <p className="small muted">"View as" at the top changes what each screen leads with. Every screen stays one click away in any view.</p>
        <h3>The words</h3>
        <dl className="guide-words">
          {WORDS.map(([w, d]) => <div key={w}><dt>{w}</dt><dd>{d}</dd></div>)}
        </dl>
      </div>
    </Modal>
  );
}
