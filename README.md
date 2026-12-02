# Draw to Explore · Multi-Representation Feedback System

Draw to Explore gives learners feedback on open-ended math and science tasks. It connects a learner's submitted drawing, an editable on-screen diagram, and an optional written explanation. Learners discuss what their diagram shows with an AI tutor, revise it on the canvas, and get feedback on the new submission.

## Enter the workspace

Enter your name on the home page to open the example picker. You can choose one
of the two examples, upload a drawing, or select **Continue last session**
when work has been saved. Refreshing an open session restores that session.

## How feedback works

1. **Submit a drawing.** Choose a built-in example or upload a drawing and provide the task text or a task figure. Add a written explanation if you wish, then select **Start feedback**. The system converts uploaded drawings into editable diagrams. Built-in examples load with diagrams already prepared.
2. **Assess the submission.** The system displays a short learning goal above the conversation. The Evaluation Agent checks the submitted diagram and explanation against the task. When a rubric is supplied, it checks each item under the annotated knowledge components (sub-KCs) and cites evidence. Otherwise, it identifies the central concepts, any supported strength, and the most important issues to address.
3. **Discuss one issue at a time.** The Tutor Agent uses the assessment and the conversation to ask the learner to explain their reasoning and inspect a relevant part of the diagram. It can highlight objects, trace connected paths, and offer more specific hints when the learner is stuck.
4. **Revise and review.** Select **Begin a revision** to edit the diagram or explanation, then select **Review changes** to submit. The Evaluation Agent reassesses changed submissions, and the Tutor Agent uses the previous and current assessments to discuss what improved or what still needs attention. When the work meets the task requirements, the Tutor confirms the result and invites further questions.

## The three agents

- **Transformation Agent** reconstructs an uploaded drawing as a structured diagram with editable objects, labels, and connections. [Source](runtime/experiments/open_ended_sketch/app/transformation_agent.py)
- **Evaluation Agent** assesses the initial submission and each changed revision. It uses the diagram's structure, the current submission image when available, and the learner's explanation to create a structured learner model for the Tutor. [Source](runtime/experiments/open_ended_sketch/app/evaluation_agent.py)
- **Tutor Agent** leads the conversation. It uses the learner model, the submitted work, and the chat history to choose the next teaching move. Ordinary chat turns reuse the latest assessment. [Source](runtime/experiments/open_ended_sketch/app/tutor_agent.py)

## Built-in examples

- **Graph `x ≤ 5` on a number line** (DrawEduMath 1507569)
- **Light paths in a dentist’s plane mirror** (PH_029). Uses the starting drawing and editable scene shared by the five simulated learners in the 2026-11-28 run.

## Deployed model configuration

The live workspace is for human participants. Tutor and the Task Goal helper use
`gpt-6-luna`, and Evaluation uses `gpt-6.2-sol` at high reasoning. Tutor uses low
reasoning by default and skips the reasoning pass for eligible conceptual
dialogue. Set `TUTOR_CONCEPTUAL_EFFORT=low` to use the default effort in those
turns. Tutor chat logs include model request duration and reasoning tokens.
The Evaluation Agent's structured learner model is saved with the submission.

## Concurrent feedback

The single Render worker accepts up to 64 running and waiting feedback requests
by default, with up to eight processing at a time. Accepted requests are saved on
the persistent disk. If the connection drops, retrying the same request ID can
reattach to its queued job or replay its saved reply.

The defaults are `FEEDBACK_CAPACITY=64`, `FEEDBACK_WORKERS=8`, and
`DB_CONNECTION_LIMIT=12`. Keep the database connection limit above the worker
count and within the available Supabase session pool. Before a study session,
measure response times at the expected load with the actual model provider.
See [validation notes](VALIDATION.md#2026-12-01--50-人集中提交) for the local burst tests.
