"""Métricas por turno dos evals: o que o passou/falhou não mostra.

Dois modelos que passam no mesmo eval podem ter chegado lá de jeitos bem
diferentes: um busca de primeira, o outro inventa, leva bronca do guardrail de
grounding e só então busca. O resultado final é igual; o comportamento, não.
Este plugin envolve o `agent.invoke` de todo teste marcado `eval` e registra,
por turno:

- ferramentas chamadas;
- intervenções do guardrail de grounding (a `HumanMessage` corretiva marcada
  com `grounding_retry` fica no histórico, então dá para contar depois);
- desistência do guardrail (a resposta virou a mensagem de bloqueio);
- tokens de entrada e saída somados das `AIMessage` do turno — a resposta
  barrada é removida do histórico, então os tokens dela não entram;
- tempo de parede do turno.

Com `EVAL_METRICS_PATH` definido, cada turno e cada resultado de teste vira uma
linha JSON nesse arquivo (acrescenta, não sobrescreve: várias rodadas do mesmo
modelo podem ir para o mesmo arquivo). Com algum turno registrado, o pytest
imprime um resumo no fim.
"""

import json
import os
import statistics
import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from resume_agent.guardrails.grounding import _BLOCK_MESSAGE, _RETRY_FLAG

_turns: list[dict] = []
_outcomes: dict[str, str] = {}


def _is_retry(message) -> bool:
    return isinstance(message, HumanMessage) and bool(
        message.additional_kwargs.get(_RETRY_FLAG)
    )


def _current_turn(messages: list) -> list:
    """Mensagens depois da última pergunta do usuário (a corretiva não conta)."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, HumanMessage) and not _is_retry(message):
            return messages[index + 1 :]
    return messages


def _turn_metrics(nodeid: str, question: str, messages: list, wall: float) -> dict:
    turn = _current_turn(messages)
    answers = [m for m in turn if isinstance(m, AIMessage)]
    usage = [m.usage_metadata or {} for m in answers]
    final = messages[-1].content if messages else ""
    return {
        "kind": "turn",
        "test": nodeid,
        "model": os.getenv("MAIN_MODEL"),
        "question": question[:80],
        "wall_s": round(wall, 2),
        "tools": [c["name"] for m in answers for c in m.tool_calls or []],
        "grounding_retries": sum(_is_retry(m) for m in turn),
        "grounding_gave_up": final == _BLOCK_MESSAGE,
        "input_tokens": sum(u.get("input_tokens", 0) for u in usage),
        "output_tokens": sum(u.get("output_tokens", 0) for u in usage),
        "answer_chars": len(final) if isinstance(final, str) else None,
    }


def _write(record: dict) -> None:
    path = os.getenv("EVAL_METRICS_PATH")
    if path:
        with open(path, "a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


@pytest.fixture(autouse=True)
def eval_metrics_recorder(request, monkeypatch):
    """Envolve o `agent.invoke` só nos testes `eval`; os demais passam direto."""
    if request.node.get_closest_marker("eval") is None:
        yield
        return

    # Import tardio: montar o agente cria o pool do checkpointer, e o conftest
    # só redireciona o DATABASE_URL para o banco de teste no corpo dele.
    from resume_agent.agent import agent

    original = agent.invoke
    nodeid = request.node.nodeid

    def recorded_invoke(payload, config=None, **kwargs):
        start = time.perf_counter()
        result = original(payload, config, **kwargs)
        question = payload["messages"][-1]["content"]
        record = _turn_metrics(
            nodeid, question, result["messages"], time.perf_counter() - start
        )
        _turns.append(record)
        _write(record)
        return result

    monkeypatch.setattr(agent, "invoke", recorded_invoke)
    yield


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    # Falha no setup também conta: o fixture `analysed` do
    # `TestJobPostingToChart` faz a primeira pergunta e já afirma sobre ela.
    if item.get_closest_marker("eval") and (
        report.when == "call" or report.outcome != "passed"
    ):
        _outcomes[item.nodeid] = report.outcome
        _write(
            {
                "kind": "test",
                "test": item.nodeid,
                "model": os.getenv("MAIN_MODEL"),
                "outcome": report.outcome,
            }
        )
    return report


def pytest_terminal_summary(terminalreporter):
    if not _turns:
        return
    write = terminalreporter.write_line
    retried = [t for t in _turns if t["grounding_retries"]]
    without_tools = [t for t in _turns if not t["tools"]]
    terminalreporter.section(f"métricas dos evals ({os.getenv('MAIN_MODEL')})")
    write(f"turnos: {len(_turns)}")
    write(
        "ferramentas por turno: média "
        f"{statistics.mean(len(t['tools']) for t in _turns):.2f}, "
        f"turnos sem nenhuma: {len(without_tools)}"
    )
    write(
        f"intervenções do grounding: {sum(t['grounding_retries'] for t in _turns)} "
        f"em {len(retried)} turnos ({len(retried) / len(_turns):.0%}); "
        f"desistências: {sum(t['grounding_gave_up'] for t in _turns)}"
    )
    write(
        "tokens de saída por turno: mediana "
        f"{statistics.median(t['output_tokens'] for t in _turns):.0f}; "
        f"tempo por turno: mediana {statistics.median(t['wall_s'] for t in _turns):.1f}s, "
        f"máximo {max(t['wall_s'] for t in _turns):.1f}s"
    )
    for turn in retried:
        status = _outcomes.get(turn["test"], "?")
        write(
            f"  grounding interveio [{status}] {turn['test']} :: {turn['question']!r}"
            f"{' (desistiu)' if turn['grounding_gave_up'] else ''}"
        )
