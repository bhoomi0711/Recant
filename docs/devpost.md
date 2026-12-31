# Devpost entry

**Tagline:** When an airline's AI wrongly refuses passengers, Recant finds them and pays them back. Once.

**Try it:** [recant-rfo0.onrender.com](https://recant-rfo0.onrender.com). No sign-up. The free server sleeps, so the first visit can take a minute. **Code:** [github.com/bhoomi0711/Recant](https://github.com/bhoomi0711/Recant)

## Inspiration

Europe's new flight compensation law entered into force on October 22, 2026, but it only applies to flights from October 23, 2027. In between, the old rules still govern. One new rule gives passengers nine months to claim. In Ireland they currently have six years.

An airline that updates its AI agent on the day the law "enters into force" starts refusing valid claims a year too early, at €250 to €600 each. When someone notices, they correct the rule. Nobody goes back for the passengers.

Companies answer for what their chatbots say. In 2024 a Canadian tribunal ordered Air Canada to pay a passenger whom its chatbot had told, wrongly, that a bereavement discount could be claimed after booking ([BBC report](https://www.bbc.com/travel/article/20240222-air-canada-chatbot-misinformation-what-travellers-should-know)).

## What it does

Recant works for the airline. You give it one complaint, and it:

1. finds the wrong rule, and proves it against a law table that knows which law covers which flight
2. finds every booking answered while the rule was wrong
3. replays each decision, first with the old rule to prove it understands what happened, then with the right one
4. pays the difference, writes to the passenger, and checks the provider's records before closing the case
5. sends anything it is unsure about to a person, with the reason

In the live demo you can kill the worker in the middle of the payments, start a new one, and watch the count carry on with nobody paid twice.

## How we built it

Eight agents, each one stage of a state machine stored in a database. Every step saves its result and its audit entry together, so a worker can die at any moment and another can continue.

Models do three jobs: investigate the complaint with read-only tools, read messages the rules are unsure about, and argue against remedies another model read. Plain code decides who is eligible and works out every amount. Gemini reads and Groq's gpt-oss-120b reviews, so no model checks its own work. Everything also runs with no model at all.

The payment key means "bring this booking up to this total", and each payment states what it expects to have been paid already. That is what stops duplicates, even when the provider takes the money and never answers, or when staff pay the same person at the same moment.

## Challenges we ran into

- **Silent mistakes are the dangerous ones.** Our tests found the rules reading "5 nights until the next flight, €375 for a bed" as a ticket price, which would have underpaid that passenger without anyone knowing. Now the rules must say when they cannot place a figure, and an underpayment counts as a wrong payment.
- **Two wrong rules can hide each other.** Fixing one alone could pay €600 where the law gives €300. The full law table is now a ceiling on every payment.
- **Our own headline was wrong.** We reviewed the project as a hostile judge would. The benchmark had counted a passenger once for every wrong rule they met, and a message could claim a €550 "meal allowance" and be paid. Now each passenger counts once, and every expense needs a receipt for exactly that amount.
- **Refusing bad phrases does not work.** We blocked "my insurer paid", then "My sister bought it" got through. So we turned it around: the rules accept a cost only when they know every word around it.
- **Repairing twice.** An early version wrote to passengers another incident had already put right. Each incident is now measured only on what it adds.

## Accomplishments that we're proud of

On ten synthetic airlines our tests never use, with a payment provider that kept failing, 4,210 passengers saw a wrong rule and 1,032 were harmed. Recant put 754 right without a person and sent 278 to one. It made 0 wrong payments and 0 duplicate payments, and missed 0 harmed passengers without a flag. Contacting everyone would have been right 24.5% of the time.

On one more unseen airline with live models, 72 cases were put right against 70 with rules alone, and 30 waited for a person instead of 35, still with nothing wrong, duplicated or missed. The gain is small, and we would rather say so.

The data is synthetic, and we wrote both the data and the rules. Payments and email go to a sandbox. The airline is fictional.

## What we learned

A law has more than one date, and the one that matters is on the ticket. We also learned that the best use of a model here is a narrow one: read a message, quote the exact words, and let code check them.

## What's next

Replaying decisions made by a real language model, which can answer differently each time. Testing on messages we did not write. Checking a rule against the law before it is published, so the mistake never reaches a passenger.

## Built with

Python, FastAPI, SQLite, HTTPX, JavaScript, Gemini, Groq, gpt-oss-120b, Docker, Render, pytest, Playwright

_Recant is a demonstration, not legal advice._
