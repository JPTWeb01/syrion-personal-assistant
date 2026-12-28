/**
 * How to use each agent, shown on its card in the Agent center. Every step names a button or
 * heading exactly as its page shows it, so keep these in step with the pages when a label changes.
 * An agent with no entry here simply shows no guide.
 */
export type AgentGuide = {
  /** The page where you use the agent, and its name in the menu. */
  href: string;
  page: string;
  steps: string[];
  /** Where its notes go, or what it needs first. */
  tip?: string;
};

export const AGENT_GUIDES: Record<string, AgentGuide> = {
  chat: {
    href: "/chat/",
    page: "Chat",
    steps: [
      "Type in the message box and press Enter. The local model answers on this PC.",
      "To use a cloud model, pick it under Model, press Review and send, then Approve and send with passkey.",
    ],
    tip: "What Chat may look up in your notes and past chats is set under Chat search in Settings.",
  },
  notes: {
    href: "/notes/",
    page: "Notes",
    steps: [
      "Press Search to find a note, or type its path under Open a note and press Open.",
      "To make one, open New note and press Create, or Use project template.",
      "Press Sort phone inbox: the local model suggests a folder for each note in 00_Inbox/Mobile. Pick them and press Send move cards.",
      "Press Review this week for each project's commits, then Save as note.",
      "Open a project note and press Refresh from repository to update it from its repo.",
    ],
    tip: "Every read or change shows a card first: Approve with passkey, or Discard. The weekly review saves to 04_Reviews.",
  },
  mail: {
    href: "/mail/",
    page: "Mail",
    steps: [
      "Press Check now, or wait: Syrion checks the decoy Gmail every 15 minutes.",
      "Suspicious mail is listed first. Read why, and don't open its links or attachments.",
      "Under Your mail, pick what to Show or a Category, or type in Search mail and press Search.",
      "Press a message to open it: its sender checks, a summary and its links as plain text.",
    ],
    tip: "Connect the decoy account first with syrion mail connect, then turn the source on: see MAIL_SETUP.md.",
  },
  receipts: {
    href: "/receipts/",
    page: "Receipts",
    steps: [
      "Press Upload receipts on the PC, or Take a photo on your phone, and pick the receipt.",
      "Wait a moment while the PC reads it with a local model: its shop, date, taxes and total fill in.",
      "Open it, compare it with the picture and fix anything wrong, especially lines flagged in yellow.",
      "Press Confirm. Only confirmed receipts count toward the month's total.",
    ],
    tip: "Reading needs the local picture model: run ollama pull gemma3:4b once on the PC.",
  },
  calendar: {
    href: "/calendar/",
    page: "Calendar",
    steps: [
      'Type what to add in your own words, like "dentist Friday 3pm", and press Suggest. Or type /calendar and the event in Chat.',
      "Check the suggestion's date, time, place and reminder. Press Change to fix anything.",
      "Press Add to Google Calendar, then approve its card under Approvals. The card says if it clashes with anything.",
      "To take an event off, press Remove from Google Calendar and approve that card too.",
    ],
    tip: "Events go on the Syrion calendar in the decoy account. Share it with your personal account to see them there.",
  },
  expenses: {
    href: "/expenses/",
    page: "Expenses",
    steps: [
      "Pick Day, Week, Pay period or Month, and use the arrows to go back to earlier ones.",
      "See the total, how it compares with the period before, and where it went by category.",
      "Under Settings, set when your week starts, when you get paid, and any budgets.",
      "Press Download CSV to take a period's receipts into a spreadsheet.",
    ],
    tip: "Only receipts you've confirmed count. Check the yellow note for any still waiting.",
  },
  jobs: {
    href: "/jobs/",
    page: "Jobs",
    steps: [
      "Press Load today's matches and approve the card.",
      "Press Start a fresh run to have Job Finder search again on GitHub, then Load again when it finishes.",
      "Press I applied on a match to log it as an application.",
    ],
    tip: "Start a fresh run needs the GitHub token set up on this PC. Syrion never applies for you.",
  },
  career: {
    href: "/applications/",
    page: "Applications",
    steps: [
      "Press Load your applications and approve the card.",
      "Fill in Log an application and press Log it, or press I applied on the Jobs page.",
      "Press Change on an application to set its status.",
      "When the status is interview, press Prepare, then Save as note.",
      "In the Study plan card, press Plan this week, approve, then Save as note.",
    ],
    tip: "Notes go to 02_Areas/Career: Applications, Interviews and Study. Create a folder in Obsidian first if it's missing.",
  },
  developer: {
    href: "/developer/",
    page: "Developer",
    steps: [
      "Press Check repositories and approve the card.",
      "Each project shows its branch, changed files, unpushed commits, stashes and worktrees.",
    ],
    tip: "A project is checked only when its note names a repo. Add one with Link a repository on the project's note in Notes.",
  },
  productivity: {
    href: "/tasks/",
    page: "Tasks",
    steps: [
      "Press Load tasks and approve the card.",
      "Press Mark done on an item and approve. It moves to that note's Done list.",
    ],
    tip: "Items come from the Next heading of each project note in 03_Projects.",
  },
  research: {
    href: "/research/",
    page: "Research",
    steps: [
      "Type a question under Ask your notes and press Ask. It answers from your notes and chats, with Sources.",
      "For a wider answer, press Ask the cloud and approve. Only the question is sent.",
      "Press Save as note and approve to keep the answer.",
    ],
    tip: "Answers save to 04_Resources/Research. Create that folder in Obsidian first.",
  },
  insights: {
    href: "/insights/",
    page: "Insights",
    steps: [
      "Open the page: the last 7 days are counted straight away.",
      "Press Count again to update the numbers.",
      "Press Save as note and approve to keep this week's numbers.",
    ],
    tip: "Notes save to 04_Reviews. The applications count needs Load your applications on Applications first.",
  },
  learning: {
    href: "/learning/",
    page: "Learning",
    steps: [
      "Press Load study plans and approve. Each plan shows its percent done.",
      "Press Tick beside a step and approve. It's marked [x] in the note.",
      "Press Quiz me on a plan and approve. Press Show answer to check yourself.",
    ],
    tip: "Make a plan with Plan this week on Applications, or write a note in 02_Areas/Career/Study with - [ ] steps. Quiz me needs the gemma3:4b model.",
  },
  brief: {
    href: "/",
    page: "Home",
    steps: ["Open Home: the Morning brief is built for you.", "Press Refresh to build it again."],
    tip: "It only reads and never proposes a change.",
  },
};
