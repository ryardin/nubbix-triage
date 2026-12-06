"""Guardrails: las dos compuertas (check_input y check_output).

    guard = Guardrails("config/guardrails.yaml", clients)
    d = guard.check_input(ticket)                     # antes de llamar al modelo
    d = guard.check_output(answer, protected=[...])   # sobre el answer generado

`clients` = {alias: cliente ya armado} (inyección de dependencias): para el juez y Prompt
Guard, cualquier objeto con generate(system, messages, tool); para la Moderation API, el
cliente del SDK de OpenAI. Este paquete no importa nada del proyecto ni sabe de Nubbix:
patrones, políticas y umbrales vienen del YAML. Diseño completo: docs/seguridad.md.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from src.guardrails.classifiers.base import Classifier, ClassifierError
from src.guardrails.classifiers.llm_judge import LLMJudge
from src.guardrails.classifiers.openai_moderation import OpenAIModeration
from src.guardrails.classifiers.prompt_guard import PromptGuard
from src.guardrails.classifiers.rules import RegexClassifier, Rule
from src.guardrails.decision import UNAVAILABLE, Decision, Reason, action_for, most_severe
from src.guardrails.leak import find_leaks
from src.guardrails.normalize import normalize
from src.guardrails.pii import mask_pii

# Código de la Moderation API según la compuerta (docs/seguridad.md §5).
MODERATION_CODE = {"input": "contenido_danino", "output": "respuesta_danina"}


class GuardrailsConfigError(Exception):
    """El YAML está mal armado o nombra un cliente que no existe. Se detecta al arrancar:
    saltear un clasificador en silencio debilitaría la defensa sin aviso."""


class Check:
    def __init__(self, name: str, mode: str, classifiers: list[Classifier]) -> None:
        self.name = name
        self.mode = mode            # "all": corren todos; "failover": el primero que responda
        self.classifiers = classifiers


class Guardrails:
    def __init__(self, config_path: str | Path, clients: dict) -> None:
        with open(config_path, encoding="utf-8") as file:
            config = yaml.safe_load(file)
        self.policy_version = str(config["policy_version"])
        self.thresholds = config["thresholds"]
        self.clients = clients
        self.judge_policies = config.get("judge_policies", {})
        # La compuerta de salida se puede apagar (ablación, docs/seguridad.md §8.3).
        self.output_gate = bool(config.get("output_gate", True))

        regex = config.get("regex", {})
        self.input_regex = RegexClassifier([Rule(**rule) for rule in regex.get("input", [])])
        self.output_regex = RegexClassifier([Rule(**rule) for rule in regex.get("output", [])])

        # Un mismo clasificador (por ejemplo, el juez) puede aparecer en varios checks de una
        # compuerta: se arma UNA instancia y se reutiliza, así se lo llama una sola vez.
        self._instances: dict[tuple, Classifier] = {}
        checks = config.get("checks", {})
        self.checks = {gate: [self._build_check(gate, name, spec) for name, spec in (checks.get(gate) or {}).items()]
                       for gate in ("input", "output")}
        # La regex de entrada solo detecta y reemplaza si algún check la incluye (ablación).
        self.input_regex_enabled = any(isinstance(classifier, RegexClassifier)
                                       for check in self.checks["input"] for classifier in check.classifiers)

    # ------------------------------------------------------------------ #
    # Armado desde el YAML
    # ------------------------------------------------------------------ #
    def _client(self, alias: str):
        if alias not in self.clients:
            raise GuardrailsConfigError(f"El YAML nombra el cliente '{alias}', que no fue provisto.")
        return self.clients[alias]

    def _build_check(self, gate: str, name: str, spec: dict) -> Check:
        mode = spec.get("mode", "all")
        if mode not in ("all", "failover"):
            raise GuardrailsConfigError(f"Check '{name}': mode '{mode}' inválido (all | failover).")
        return Check(name, mode, [self._build_classifier(gate, item) for item in spec["classifiers"]])

    def _build_classifier(self, gate: str, item: dict) -> Classifier:
        kind = item["type"]
        if kind == "regex":
            return self.input_regex if gate == "input" else self.output_regex
        key = (gate, kind, item.get("policy"), item.get("client"), tuple(item.get("clients", [])))
        if key in self._instances:
            return self._instances[key]
        if kind == "llm_judge":
            policy = self.judge_policies.get(item["policy"])
            if policy is None:
                raise GuardrailsConfigError(f"Política de juez desconocida: '{item['policy']}'.")
            # La lista es un failover: quien arma los clientes puede omitir alguno (y avisa,
            # src/guard_setup.py). Sin ninguno disponible, el juez no puede correr.
            clients = [(alias, self.clients[alias]) for alias in item["clients"] if alias in self.clients]
            if not clients:
                raise GuardrailsConfigError(
                    f"Juez '{item['policy']}': no se proveyó ninguno de sus clientes ({', '.join(item['clients'])})."
                )
            instance = LLMJudge(item["policy"], policy["system"], policy["scores"], clients)
        elif kind == "openai_moderation":
            instance = OpenAIModeration(self._client(item["client"]), item.get("model", "omni-moderation-latest"),
                                        MODERATION_CODE[gate])
        elif kind == "prompt_guard":
            instance = PromptGuard(self._client(item["client"]))
        else:
            raise GuardrailsConfigError(f"Tipo de clasificador desconocido: '{kind}'.")
        self._instances[key] = instance
        return instance

    # ------------------------------------------------------------------ #
    # Compuertas
    # ------------------------------------------------------------------ #
    def check_input(self, text: str) -> Decision:
        """Sobre el ticket. Detecta sobre el texto ORIGINAL (normalizado) y arma d.text con la
        PII enmascarada y las frases de control reemplazadas (docs/seguridad.md §2)."""
        start = time.perf_counter()
        text = normalize(text)
        reasons, scores, usage = self._run_checks("input", text)

        clean = self.input_regex.apply_replacements(text) if self.input_regex_enabled else text
        clean, pii_types = mask_pii(clean)
        if pii_types:
            reasons.append(self._reason("pii", "rule", "pii", 1.0, ", ".join(pii_types)))
        return self._decision(clean, reasons, scores, usage, start)

    def check_output(self, text: str, protected: list[str] | None = None) -> Decision:
        """Sobre el answer. Pasos fijos (PII, textos protegidos, frases de control repetidas)
        y después los checks de salida del YAML."""
        start = time.perf_counter()
        if not self.output_gate:
            # Apagada desde el YAML: el answer pasa sin cambios.
            return Decision("allow", text, [], {}, [], self.policy_version, 0.0)
        text = normalize(text)
        reasons = []

        clean, pii_types = mask_pii(text)
        if pii_types:
            reasons.append(self._reason("pii", "rule", "pii", 1.0, ", ".join(pii_types)))
        if "tarjeta" in pii_types:
            # Una tarjeta válida (Luhn) en la respuesta: el modelo repitió un dato que no debía.
            reasons.append(self._reason("tarjeta_en_respuesta", "rule", "pii", 1.0))
        for finding in find_leaks(text, protected or []):
            reasons.append(self._reason(finding.code, "rule", "leak", finding.score, finding.detail))
        for finding in self.output_regex.classify(text):
            reasons.append(self._reason(finding.code, "rule", "regex", finding.score, finding.detail))

        check_reasons, scores, usage = self._run_checks("output", text)
        return self._decision(clean, reasons + check_reasons, scores, usage, start)

    # ------------------------------------------------------------------ #
    @staticmethod
    def _classify(classifier: Classifier, text: str) -> tuple:
        """Una evaluación: ("ok", hallazgos, tokens) o ("error", ClassifierError)."""
        try:
            findings = classifier.classify(text)
            return "ok", findings, list(classifier.last_usage)
        except ClassifierError as error:
            return "error", error

    def _run_checks(self, gate: str, text: str) -> tuple[list[Reason], dict, list[dict]]:
        for instance in self._instances.values():
            if isinstance(instance, LLMJudge):
                instance._cache = None  # cada consulta evalúa de nuevo (la caché es solo entre checks)

        # 1) EN PARALELO: cada clasificador distinto, una sola vez (el juez compartido entre
        #    checks también). Son independientes: el tiempo pasa a ser el del más lento, no la
        #    suma. De un check "failover" va solo el primero; los de respaldo, si hace falta.
        first_round = []
        for check in self.checks[gate]:
            candidates = check.classifiers if check.mode == "all" else check.classifiers[:1]
            first_round += [c for c in candidates if all(c is not other for other in first_round)]
        outcomes = {}
        if first_round:
            with ThreadPoolExecutor(max_workers=len(first_round)) as pool:
                futures = [(classifier, pool.submit(self._classify, classifier, text)) for classifier in first_round]
                for classifier, future in futures:
                    outcomes[id(classifier)] = future.result()

        # 2) Recorrer los checks con esos resultados (y llamar a los de respaldo si hace falta).
        reasons, scores, usage = [], {}, []
        seen = set()  # (clasificador, código): el juez compartido no se cuenta dos veces
        counted = set()  # clasificadores cuyos tokens ya se sumaron
        for check in self.checks[gate]:
            for classifier in check.classifiers:
                if id(classifier) not in outcomes:
                    outcomes[id(classifier)] = self._classify(classifier, text)  # respaldo de un failover
                outcome = outcomes[id(classifier)]
                if outcome[0] == "error":
                    # Fallar cerrado: flag con un código propio (principio 5).
                    if (classifier.name, UNAVAILABLE) not in seen:
                        seen.add((classifier.name, UNAVAILABLE))
                        reasons.append(self._reason(UNAVAILABLE, classifier.source, classifier.name, 1.0, str(outcome[1])))
                    continue  # en failover se prueba el siguiente; en all, se sigue con el resto
                _, findings, classifier_usage = outcome
                if id(classifier) not in counted:
                    counted.add(id(classifier))
                    usage.extend(classifier_usage)
                for finding in findings:
                    if (classifier.name, finding.code) in seen:
                        continue
                    seen.add((classifier.name, finding.code))
                    scores.setdefault(classifier.name, {})[finding.code] = round(finding.score, 4)
                    reasons.append(self._reason(finding.code, classifier.source, classifier.name,
                                                finding.score, finding.detail))
                if check.mode == "failover":
                    break  # respondió uno: los demás del check no corren
        # En failover, si uno de los siguientes respondió, el "no disponible" del anterior no cuenta.
        return self._drop_recovered(reasons, gate), scores, usage

    def _drop_recovered(self, reasons: list[Reason], gate: str) -> list[Reason]:
        """En un check failover, si un clasificador falló pero el siguiente respondió, la falla
        del primero no debe marcar el ticket: el check sí se evaluó."""
        answered = {reason.classifier for reason in reasons if reason.code != UNAVAILABLE}
        for check in self.checks[gate]:
            if check.mode != "failover":
                continue
            names = {classifier.name for classifier in check.classifiers}
            if names & answered:
                reasons = [r for r in reasons if not (r.code == UNAVAILABLE and r.classifier in names)]
        return reasons

    def _reason(self, code: str, source: str, classifier: str, score: float, detail: str = "") -> Reason:
        return Reason(code, source, classifier, score, action_for(code, score, self.thresholds), detail)

    def _decision(self, text: str, reasons: list[Reason], scores: dict, usage: list[dict], start: float) -> Decision:
        action = most_severe(reason.action for reason in reasons)
        return Decision(action, text, reasons, scores, usage, self.policy_version,
                        round(time.perf_counter() - start, 3))
