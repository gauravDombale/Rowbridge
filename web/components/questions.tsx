"use client";

import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Notice } from "@/components/notice";
import { answerQuestions, type ImportView, type Option, type QuestionView } from "@/lib/api";
import { call } from "@/lib/calls";

const MAX_RADIOS = 6;
/** What a menu holds for "this value means nothing". The API takes null for it. */
const NO_MEANING = "";

type Answer = string | Record<string, string | null>;
type Answers = Record<string, Answer | undefined>;

function firstAnswers(questions: QuestionView[]): Answers {
  return Object.fromEntries(
    questions.map((question) => [
      question.id,
      question.kind === "value_meaning" ? {} : (question.preselected ?? undefined),
    ]),
  );
}

function isComplete(question: QuestionView, answer: Answer | undefined): boolean {
  if (question.kind !== "value_meaning") return typeof answer === "string";
  return typeof answer === "object" && question.values.every((value) => value in answer);
}

export function Questions({
  view,
  onAnswered,
}: {
  view: ImportView;
  onAnswered: (view: ImportView) => void;
}) {
  const [answers, setAnswers] = useState(() => firstAnswers(view.questions));
  const [incomplete, setIncomplete] = useState(false);
  const send = useMutation({
    mutationFn: () =>
      call(
        answerQuestions({
          path: { import_id: view.id },
          body: {
            answers: view.questions.map((question) => ({
              question_id: question.id,
              value: answers[question.id] ?? "",
            })),
          },
        }),
      ),
    onSuccess: onAnswered,
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    const complete = view.questions.every((q) => isComplete(q, answers[q.id]));
    setIncomplete(!complete);
    if (complete) send.mutate();
  }

  const count = view.questions.length;
  return (
    <form onSubmit={submit} noValidate className="grid gap-4" aria-labelledby="questions-title">
      <h2 id="questions-title" className="font-semibold text-2xl">
        {count === 1 ? "One question about this file" : `${count} questions about this file`}
      </h2>
      {view.questions.map((question) => (
        <fieldset key={question.id} className="panel grid gap-4 p-4 sm:p-6">
          <legend className="float-left font-semibold text-lg">{question.text}</legend>
          <Evidence question={question} />
          {question.kind === "value_meaning" ? (
            <Meanings
              question={question}
              answer={answers[question.id]}
              onChange={(answer) => setAnswers({ ...answers, [question.id]: answer })}
            />
          ) : (
            <Choice
              question={question}
              answer={answers[question.id]}
              onChange={(answer) => setAnswers({ ...answers, [question.id]: answer })}
            />
          )}
        </fieldset>
      ))}
      {incomplete && <Notice tone="alarm">Answer every question first.</Notice>}
      {send.isError && <Notice tone="alarm">{send.error.message}</Notice>}
      <button type="submit" className="button justify-self-start" disabled={send.isPending}>
        {send.isPending ? "Sending…" : "Continue"}
      </button>
    </form>
  );
}

function Evidence({ question }: { question: QuestionView }) {
  return (
    <div className="grid min-w-0 gap-3">
      {question.detail && <p className="max-w-prose text-soft">{question.detail}</p>}
      {question.samples.length > 0 && question.kind !== "value_meaning" && (
        <p>
          <span className="text-soft">From your file: </span>
          <Cells values={question.samples} />
        </p>
      )}
      {question.code && (
        // Scrolls sideways, so it has to be reachable by keyboard
        // biome-ignore lint/a11y/noNoninteractiveTabindex: see above
        <pre tabIndex={0} className="overflow-x-auto rounded-md bg-page p-3 font-mono text-sm">
          {question.code}
        </pre>
      )}
      {question.examples.length > 0 && (
        <BeforeAfter examples={question.examples} caption="What it does to your values" />
      )}
    </div>
  );
}

export function Cells({ values }: { values: string[] }) {
  return <span className="break-words font-mono text-before text-sm">{values.join(" · ")}</span>;
}

export function BeforeAfter({
  examples,
  caption,
}: {
  examples: { before: string; after: string | null }[];
  caption: string;
}) {
  return (
    <table className="w-full table-fixed text-left font-mono text-sm">
      <caption className="sr-only">{caption}</caption>
      <thead className="sr-only">
        <tr>
          <th scope="col">Before</th>
          <th scope="col">After</th>
        </tr>
      </thead>
      <tbody>
        {examples.map(({ before, after }) => (
          <tr key={before} className="align-top">
            <td className="break-words py-0.5 pr-3 text-before">{before}</td>
            <td className="break-words py-0.5 font-semibold text-accent">
              {after ?? <span className="font-normal font-sans text-soft">empty</span>}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Choice({
  question,
  answer,
  onChange,
}: {
  question: QuestionView;
  answer: Answer | undefined;
  onChange: (answer: string) => void;
}) {
  if (question.options.length > MAX_RADIOS) {
    return (
      <OptionMenu
        label={question.text}
        options={question.options}
        value={typeof answer === "string" ? answer : undefined}
        onChange={onChange}
      />
    );
  }
  return (
    <div className="grid gap-2">
      {question.options.map((option) => (
        <label
          key={option.value}
          className="flex min-h-11 cursor-pointer items-start gap-3 rounded-md border border-line p-3 has-checked:border-accent has-checked:bg-tint"
        >
          <input
            type="radio"
            name={question.id}
            value={option.value}
            checked={answer === option.value}
            onChange={() => onChange(option.value)}
            className="mt-1 size-4 accent-accent"
          />
          <span className="grid min-w-0">
            <span className="break-words font-medium">{option.label}</span>
            {option.samples && option.samples.length > 0 && <Cells values={option.samples} />}
          </span>
        </label>
      ))}
    </div>
  );
}

function OptionMenu({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: Option[];
  value: string | undefined;
  onChange: (value: string) => void;
}) {
  const chosen = options.find((option) => option.value === value);
  return (
    <div className="grid gap-2">
      <select
        aria-label={label}
        className="field max-w-md"
        value={value ?? "undecided"}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="undecided" disabled>
          Choose one
        </option>
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      {chosen?.samples && chosen.samples.length > 0 && <Cells values={chosen.samples} />}
    </div>
  );
}

function Meanings({
  question,
  answer,
  onChange,
}: {
  question: QuestionView;
  answer: Answer | undefined;
  onChange: (answer: Record<string, string | null>) => void;
}) {
  const meanings = typeof answer === "object" ? answer : {};
  const options = [
    ...question.options,
    { value: NO_MEANING, label: "Nothing. Leave it empty", samples: [] },
  ];
  return (
    <ul className="grid gap-3">
      {question.values.map((value) => (
        <li key={value} className="grid items-center gap-2 sm:grid-cols-2">
          <Cells values={[value]} />
          <OptionMenu
            label={`What "${value}" means`}
            options={options}
            value={value in meanings ? (meanings[value] ?? NO_MEANING) : undefined}
            onChange={(meaning) =>
              onChange({ ...meanings, [value]: meaning === NO_MEANING ? null : meaning })
            }
          />
        </li>
      ))}
    </ul>
  );
}
