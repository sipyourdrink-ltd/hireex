import { readFileSync } from "node:fs";
import { reviewReply } from "../../web/lib/reply-suggestion.ts";

// The production paste field accepts one message and a user-selected application.
// Each observation receives its own read. No confirmation handler is invoked.
const messages = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(messages.map((message) => reviewReply(message, "applied"))));
