# How agent-docs-eval works, in plain language

This is a tour for a reader who does not write code. It covers how the pieces fit, why I made the choices I made, and what I learned building it with Claude Code.

## The question

When a company writes documentation, more and more of its readers are AI agents. A developer asks Claude a question, and Claude answers from whatever it can reach. So a docs team now has a second question beside "is this page clear?": does this page help an agent get the answer right?

You can guess at that, or you can measure it. This project measures it. You write questions whose answers are facts in your docs, and the harness asks a model each question with and without the docs, then checks the answers.

## A grid of small experiments

Picture a spreadsheet. Each row is a question. Across the top are four ways the model might reach the docs: not at all, a docs file pasted into its instructions, fetching pages from the site, and calling the site's MCP server (a standard way for an AI app to use tools that live somewhere else). That grid is repeated for a small model and a large one, and the whole thing runs three times, because a model can answer the same question differently twice.

Each square in that grid is a "cell". One cell is one question, one route, one model, one run.

## The pieces

**The suite** is a folder: one settings file that says where the docs live, plus one small file per question. Each question file holds the question and the checks that decide whether an answer is right.

**The request builder** (`conditions.py`) turns one cell into the exact message sent to Claude. The four routes differ only here. Everything else, the instructions and the question, is the same, so the route is the only thing being compared.

**The runner** (`runner.py`) sends the requests a few at a time. When the API says "slow down", it waits and tries again. After each answer it writes one line to a results file and never edits an old line. If the run stops halfway, the next run reads that file and skips every cell that already has a graded answer. A cell that hit an error, or whose turn stopped before the model finished, is asked again. When an error is one that every later request would repeat, such as a bad key, the runner stops the whole run instead of paying to hear the same error again.

**The graders** (`grading.py`) read the model's final answer and apply simple checks: does it contain these words, does it avoid these words, does it match this pattern, is the first number in it the right one. Capital letters and extra spaces are ignored. A reply that never gives its final answer on an `ANSWER:` line fails.

**The report** (`report.py`) counts passes per square and draws one chart: the four routes across the bottom, a dot for each model, and the percentage printed beside each dot. A thin bar shows the best and worst single run, so you can see how much the number moved between runs. Under the chart it counts what could make a rate misleading. The most important count is failed fetches and tool calls, so a site that did not respond does not pass for a wrong answer.

**The command line** (`cli.py`) ties it together with a handful of commands. Only `run` calls the API, and only `run` spends money.

## Decisions, and why

**Lint before you spend anything.** Docs change. If a page is rewritten and the answer to a question disappears, that question now tests nothing, and every request spent on it is wasted. `lint` reads the docs file on your own machine and checks that every expected answer is still in it. It costs nothing, so it should run first, every time.

**A hard cap on requests.** `run` will not start unless you say the most requests it may send, and it stops the moment it reaches that number, retries included. I wanted the cost of a mistake to be bounded before the run started, not discovered after.

**No AI grading the AI.** It is tempting to have a second model judge whether an answer is right. But then the score depends on two models, and the judge has its own bad days. Every question here has a factual answer, so a plain check is enough, and anyone can read the question file and see exactly why an answer passed or failed.

**One place for every API detail.** The model names, the web fetch tool's version string, and the MCP beta header all live in one settings file. These names changed several times in 2025 and 2026. When they change again, you edit one file, and the notes say where each value came from.

**Honest about what has not happened.** The README says near the top that I have not run this against the live API yet, and the results section is empty. I would rather show an empty results section than a made-up number.

## What I learned

The hardest part was not the code. It was the questions. A good question has one right answer that sits in the docs in plain words, and a wrong answer that a model might reach for. Some of the best questions in the demo suite are the ones where the small model's number and the large model's number sit side by side in the same table, so a careless read picks the wrong one.

The second lesson was that facts about the API go stale fast. Claude Code's own reference notes named one version of the web fetch tool, the live documentation named a newer one, and the installed software library agreed with the documentation. I checked all of them and wrote down which one I followed, with the date.

The third lesson came from review. Two reviewers read the first version against the public docs and found places where the harness would have scored a broken route as a wrong answer. A fetch the site refused looked like any other miss, and so did a turn cut off before the model finished. Neither would have shown up as an error. Now each one is recorded and counted, and the questions whose answers a prompt gave away are gone.

I also had to be clear about scope. My earlier eval checked whether the code an agent wrote actually ran. This one checks answers to questions. That is a smaller claim, and the README says so.
