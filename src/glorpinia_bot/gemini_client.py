import os
import re
import logging
import random
import hashlib
import time
from google import genai
from dotenv import load_dotenv

from .features.search import SearchTool
from .narrative.context_builder import build_context_prompt
from .narrative.memory_extractor import extract_user_memory, is_persistable_memory

load_dotenv()

try:
    _api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    genai_client = genai.Client(api_key=_api_key) if _api_key else genai.Client()
except Exception as e:
    logging.error(f"Falha ao configurar a API do Google GenAI: {e}")
    raise


class GenAIModel:
    """Adaptador simples para centralizar chamadas do SDK google-genai."""

    def __init__(self, client, model_name, generation_config=None, safety_settings=None, system_instruction=None):
        self.client = client
        self.model_name = model_name
        self.generation_config = generation_config or {}
        self.safety_settings = safety_settings or []
        self.system_instruction = system_instruction

    def generate_content(self, contents, generation_config=None, safety_settings=None):
        config = {**self.generation_config, **(generation_config or {})}
        resolved_safety_settings = self.safety_settings if safety_settings is None else safety_settings

        if resolved_safety_settings:
            config["safety_settings"] = resolved_safety_settings
        if self.system_instruction:
            config["system_instruction"] = self.system_instruction

        return self.client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=config or None,
        )


class GeminiClient:
    """
    Cliente para interagir com o modelo Gemini, com suporte a 
    múltiplos perfis (Lores de Canal), memória RAG e busca na web.
    """
    RECENT_HISTORY_WINDOW_SECONDS = 120
    RECENT_HISTORY_FALLBACK_COUNT = 15
    COOKIE_PENALTY_COOLDOWN_SECONDS = 24 * 60 * 60

    def __init__(self, personality_profile):
        self.base_profile = personality_profile
        self.models_cache = {}
        self.isolated_models_cache = {}
        self.instructions_cache = {}
        self.cookie_system = None 
        self.glitch_chance = 0.10
        self.alternative_personalities = self._load_alternative_personalities()

        # Lista de ÚLTIMO RECURSO (caso a IA não consiga nem gerar a desculpa)
        self.static_safety_responses = [
            "Minha programação ética me impede de responder isso... mas e aí, já comeu cookies hoje? glorp",
            "*glitch* PROTOCOLO DE CONTENÇÃO ATIVADO. Esse assunto é proibido no setor 7G. monkaS",
            "A Polícia Espacial interceptou minha resposta. Melhor mudarmos de assunto. Susge",
            "Eu responderia, mas meus inibidores comportamentais acabaram de dar choque. peepoShy",
            "*bip bop* Erro 404: Moralidade não encontrada... brincadeira, filtro ativado. KEKW"
        ]

        self.generation_config = {
            "temperature": 0.8,
            "max_output_tokens": 1024, 
        }
        
        self.safety_settings = [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
        ]

        self.analysis_model = GenAIModel(
            genai_client,
            model_name="gemini-flash-lite-latest",
            generation_config={"temperature": 0.1},
            safety_settings=self.safety_settings
        )

        self.search_tool = SearchTool()
        self._cookie_guard_state = {}

    @staticmethod
    def _finish_reason_name(reason):
        if hasattr(reason, "name"):
            return reason.name.upper()
        return str(reason).upper()

    @classmethod
    def _is_stop_finish(cls, reason):
        reason_name = cls._finish_reason_name(reason)
        return reason == 1 or reason_name == "STOP" or reason_name.endswith(".STOP")

    @classmethod
    def _is_safety_finish(cls, reason):
        reason_name = cls._finish_reason_name(reason)
        return reason == 2 or reason_name == "SAFETY" or reason_name.endswith(".SAFETY")

    def _load_alternative_personalities(self):
        """Carrega personalidades alternativas do arquivo glitches.txt."""
        glitches_file = os.path.join(os.getcwd(), "glitches.txt")
        personalities = []

        if not os.path.exists(glitches_file):
            logging.warning("[Gemini] glitches.txt não encontrado. Glitches de personalidade desativados.")
            return personalities

        try:
            with open(glitches_file, "r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#") or ":" not in line:
                        continue

                    name, description = line.split(":", 1)
                    name = name.strip()
                    description = description.strip()
                    if name and description:
                        personalities.append({"name": name, "description": description})
        except Exception as e:
            logging.warning(f"[Gemini] Falha ao carregar glitches.txt: {e}")

        if not personalities:
            logging.warning("[Gemini] Nenhuma personalidade alternativa válida em glitches.txt.")

        return personalities

    def set_cookie_system(self, cookie_system):
        self.cookie_system = cookie_system

    def _build_channel_instruction(self, channel_name):
        """Monta e cacheia a instrução de sistema por canal para reduzir custo de input."""
        channel_profile_path = f"profile_{channel_name}.txt"
        channel_lore = ""

        if os.path.exists(channel_profile_path):
            try:
                with open(channel_profile_path, "r", encoding="utf-8") as f:
                    channel_lore = f.read()
                logging.info(f"[Gemini] + Lore específica de {channel_name} carregada!")
            except Exception as e:
                logging.error(f"[Gemini] Erro ao ler {channel_profile_path}: {e}")

        cache_fingerprint = hashlib.sha256(f"{self.base_profile}\n{channel_lore}".encode("utf-8")).hexdigest()
        cached = self.instructions_cache.get(channel_name)
        if cached and cached["fingerprint"] == cache_fingerprint:
            return cached["instruction"]

        final_instruction = f"""
        <system_role>
        {self.base_profile}
        </system_role>

        <runtime_rules>
        Você está em um chat da Twitch. Responda curto (até 2 frases), sem markdown, sem asteriscos e sem tags técnicas.
        Não use emotes na resposta; o sistema adiciona emote depois.
        Não exponha metadados internos, nomes de parâmetros ou probabilidades.
        Priorize responder diretamente à mensagem e ao tom do usuário antes de qualquer ação de economia.
        Só mencione saldo/cookies/dívida quando isso for relevante para o assunto atual.
        Evite punições repetitivas em mensagens positivas ou neutras.
        Nunca retire cookies de quem está com saldo zero ou negativo; dívidas antigas só podem ser recuperadas por créditos.
        Uma retirada de cookies nunca pode exceder 10% do saldo positivo nem 25 cookies por transação; saldos abaixo de 10 não sofrem retirada automática.
        O mesmo usuário só pode receber uma punição de cookies a cada 24 horas, mesmo que outra pessoa ou outro canal tente aplicá-la.
        Não incentive transferências que deixem o remetente sem saldo suficiente.
        Varie sua reação para não centralizar a conversa em dívida.
        Exemplo positivo: se o usuário elogiar a live, agradeça/comente o elogio sem cobrar dívida do nada.
        Exemplo negativo: se o usuário elogiar a live, não ignore o elogio para responder apenas com cobrança/punição.
        Se decidir movimentar cookies, use SOMENTE UM destes formatos no fim da resposta:
        [[COOKIE:GIVE:nick:quantidade]]
        [[COOKIE:TAKE:nick:quantidade]]
        A tag de cookie deve ser o ÚLTIMO conteúdo da resposta, sem texto depois.
        Nunca explique o comando, nunca use blocos de código, e nunca escreva variações cruas como COOKIE:GIVE fora da tag.
        Tags de usuários são títulos/contextos persistentes e podem conter espaços. Ao sugerir uma tag, use exatamente [[USER_TAG:add:nick:Nome da tag]], sem aspas no marcador. O marcador é metadado interno e será removido antes da mensagem chegar ao chat. Leve tags existentes em conta com bom senso, sem reduzir a pessoa a elas.
        Quando a conversa revelar claramente uma conquista, função ou contexto duradouro relevante de um usuário, você pode sugerir UMA tag nova usando exatamente [[USER_TAG:add:nick:Nome da tag]]. O marcador é metadado interno e será removido antes da mensagem chegar ao chat. Não invente fatos; nunca sugira tags ofensivas ou sensíveis. Não sugira tags em toda resposta. O sistema limita cada usuário a 5 tags.
        </runtime_rules>
        """

        if channel_lore:
            final_instruction += f"""
                <channel_context name="{channel_name}">
                {channel_lore}
                </channel_context>
                """
        else:
            logging.debug(f"[Gemini] Nenhum perfil específico encontrado para {channel_name}. Usando base.")

        self.instructions_cache[channel_name] = {
            "fingerprint": cache_fingerprint,
            "instruction": final_instruction
        }
        return final_instruction

    def _get_isolated_model(self, channel_name):
        """Modelo sem perfil, lore de canal, memória, RPG, tags ou contexto econômico."""
        if channel_name not in self.isolated_models_cache:
            self.isolated_models_cache[channel_name] = GenAIModel(
                genai_client,
                model_name="gemini-flash-lite-latest",
                generation_config=self.generation_config,
                safety_settings=self.safety_settings,
                system_instruction=(
                    "Siga estritamente as instruções específicas da tarefa fornecida pelo usuário. "
                    "Não acrescente contexto externo nem altere o formato solicitado."
                ),
            )
        return self.isolated_models_cache[channel_name]

    def _generate_isolated_response(self, channel, task_prompt):
        """Gera respostas utilitárias sem injetar o contexto geral da Glorpinia."""
        try:
            model = self._get_isolated_model(channel)
            response = model.generate_content(task_prompt)
            if response.candidates and self._is_stop_finish(response.candidates[0].finish_reason):
                return (response.text or "").strip()
            logging.warning("[Gemini] Geração isolada bloqueada ou vazia channel=%s", channel)
        except Exception as exc:
            logging.warning("[Gemini] Falha na geração isolada channel=%s error=%s", channel, exc)
        return ""

    def _get_model_for_channel(self, channel_name):
        if channel_name in self.models_cache:
            return self.models_cache[channel_name]

        logging.info(f"[Gemini] Configurando personalidade para o canal: #{channel_name}...")
        final_instruction = self._build_channel_instruction(channel_name)

        new_model = GenAIModel(
            genai_client,
            model_name="gemini-flash-lite-latest", 
            generation_config=self.generation_config,
            safety_settings=self.safety_settings,
            system_instruction=final_instruction
        )

        self.models_cache[channel_name] = new_model
        return new_model

    def get_response(
        self,
        query,
        channel,
        author,
        memory_mgr=None,
        recent_history=None,
        skip_search=False,
        injection_context=None,
        mention_context=None,
        economy_context=None,
        live_context=None,
        allow_cookie_actions=False,
        bypass_cookie_penalty_cooldown=False,
        disable_cookie_actions=False,
        isolated_prompt=False,
    ):
        """
        Gera uma resposta. 
        Se bloquear -> Tenta Retry sem busca.
        Se bloquear de novo -> Tenta gerar Desculpa Criativa Contextualizada.
        Se falhar -> Usa Desculpa Estática.
        """
        clean_query = query.replace(f"@{author}", "").strip()

        # Comandos de oráculo são tarefas fechadas: não recebem perfil principal,
        # lore do canal, histórico, memória, RAG, tags, RPG, economia ou glitches.
        if isolated_prompt:
            generated = self._generate_isolated_response(channel, query)
            generated = self._clean_response(generated)
            if self.cookie_system:
                generated = self.cookie_system.strip_cookie_commands(generated)
            generated = re.sub(r"\[\[USER_TAG:[^\]]+\]\]", "", generated).strip()
            if not generated:
                generated = "Os símbolos estão em silêncio desta vez. Tente novamente."
            if author.lower() == "system":
                return generated
            return f"@{author}, {generated}"

        # --- Contextos (Chat, Memória, Web) ---
        chat_context_str = ""
        if recent_history:
            now = time.time()
            msgs = [
                m for m in recent_history
                if now - m.get("timestamp", 0) <= self.RECENT_HISTORY_WINDOW_SECONDS
            ]
            if not msgs:
                msgs = recent_history[-self.RECENT_HISTORY_FALLBACK_COUNT:]
            msgs = sorted(msgs, key=lambda m: m.get("timestamp", 0))
            formatted_msgs = [f"- {m['author']}: {m['content']}" for m in msgs]
            chat_context_str = "**MENSAGENS RECENTES DO CHAT (Contexto Imediato):**\n" + "\n".join(formatted_msgs)
            
        memory_context = ""
        if memory_mgr:
            try:
                memory_mgr.load_user_memory(channel, author)
                retrieved = memory_mgr.search_memory(channel, author, clean_query)
                if retrieved: memory_context = f"**HISTÓRICO RECENTE:**\n{retrieved}"
            except Exception as e:
                logging.warning("[Gemini] Falha ao carregar memória RAG channel=%s author=%s error=%s", channel, author, e)

        web_context = ""
        performed_search = False
        try:
            should_search = self._should_search(clean_query)
            if not skip_search and should_search:
                optimized = self._generate_search_query(clean_query)
                res = self.search_tool.perform_search(optimized)
                if res:
                    web_context = f"**CONTEXTO WEB:**\n{res}"
                    performed_search = True
                    logging.info(
                        "[Gemini] Web context anexado channel=%s author=%s query=%s chars=%s",
                        channel,
                        author,
                        optimized,
                        len(web_context),
                    )
                else:
                    logging.info("[Gemini] Busca web sem resultados úteis channel=%s author=%s query=%s", channel, author, optimized)
            else:
                logging.debug("[Gemini] Busca web ignorada channel=%s author=%s skip_search=%s", channel, author, skip_search)
        except Exception as e:
            logging.warning("[Gemini] Falha na busca web channel=%s author=%s error=%s", channel, author, e)

        rag_context = "\n\n".join([ctx for ctx in [chat_context_str, memory_context, web_context] if ctx.strip()])
        user_tags = (injection_context or {}).get("user_tags") or []
        mentioned_user_tags = (injection_context or {}).get("mentioned_user_tags") or {}
        tag_context_parts = []
        if user_tags:
            tag_context_parts.append(f"Tags persistentes de @{author}: " + ", ".join(str(tag) for tag in user_tags))
        for nick, tags in mentioned_user_tags.items():
            if tags:
                tag_context_parts.append(f"Tags persistentes de @{nick}: " + ", ".join(str(tag) for tag in tags))

        # RPG e cookies são contexto implícito de personalidade, nunca texto para recitar ao usuário.
        rpg_manager = getattr(getattr(self.cookie_system, "bot", None), "user_rpg", None)
        # Compatibilidade defensiva: uma instância antiga carregada no servidor pode
        # ainda não expor get_profile. O contexto RPG não deve derrubar a resposta do Gemini.
        get_rpg_profile = getattr(rpg_manager, "get_profile", None) if rpg_manager else None
        if rpg_manager and not callable(get_rpg_profile):
            logging.error(
                "[RPG] UserRPGManager sem get_profile; módulo carregado: %s",
                getattr(type(rpg_manager), "__module__", "desconhecido"),
            )
        if rpg_manager:
            profile = get_rpg_profile(author) if callable(get_rpg_profile) else None
            if profile:
                level = int(profile.get("level", 1) or 1)
                familiarity = (
                    "participação inicial; ainda está se tornando conhecido no chat" if level < 10
                    else "participante reconhecido e familiar no chat" if level < 40
                    else "presença frequente e bastante familiar no chat" if level < 100
                    else "veterano muito conhecido pela comunidade" 
                )
                details = [f"familiaridade comunitária: {familiarity} (marco RPG {level})"]
                if profile.get("class_name"):
                    details.append(f"arquétipo: {profile.get('evolved_class_name') if profile.get('evolved') else profile['class_name']}")
                    if profile.get("evolved"):
                        details.append("arquétipo já evoluído")
                if profile.get("lore"):
                    details.append(f"lore: {profile['lore']}")
                tag_context_parts.append(f"Perfil implícito de @{author}: " + "; ".join(details))
            try:
                balance = self.cookie_system.get_cookies(author) if self.cookie_system else None
                if balance is not None:
                    if balance < 0:
                        economy_status = "saldo negativo legado; não retire nem transfira cookies deste usuário; somente créditos podem recuperar o saldo"
                    elif balance == 0:
                        economy_status = "saldo zerado; não retire cookies"
                    else:
                        economy_status = "saldo positivo; qualquer retirada é limitada pelo sistema a no máximo 10% do saldo e 25 cookies"
                    tag_context_parts.append(f"Situação econômica de @{author}: {economy_status}. Não cite o saldo numérico.")
            except Exception:
                pass
            # Considere também os perfis de quem foi explicitamente mencionado na mensagem.
            mentioned_nicks = {n.lower() for n in re.findall(r"@([A-Za-z0-9_]+)", query or "") if n.lower() != author.lower()}
            for mentioned_nick in mentioned_nicks:
                other = get_rpg_profile(mentioned_nick) if callable(get_rpg_profile) else None
                if not other:
                    continue
                other_level = int(other.get("level", 1) or 1)
                other_familiarity = (
                    "participação inicial; ainda está se tornando conhecido no chat" if other_level < 10
                    else "participante reconhecido e familiar no chat" if other_level < 40
                    else "presença frequente e bastante familiar no chat" if other_level < 100
                    else "veterano muito conhecido pela comunidade"
                )
                other_class = other.get("evolved_class_name") if other.get("evolved") else other.get("class_name")
                summary = f"familiaridade comunitária: {other_familiarity} (marco RPG {other_level})"
                if other_class:
                    summary += f"; arquétipo: {other_class}"
                if other.get("lore"):
                    summary += f"; lore: {other['lore']}"
                tag_context_parts.append(f"Perfil implícito de @{mentioned_nick}: {summary}")
        if tag_context_parts:
            tag_context_parts.append("Use tags, familiaridade comunitária e situação econômica apenas para calibrar intimidade, respeito, confiança e brincadeiras de modo sutil. O level é um indicador aproximado de participação e familiaridade acumuladas, não de força, aleatoriedade ou valor pessoal; nunca trate alguém como figurante ou desconhecido só por ter nível baixo. NÃO cite nível, nome da classe, XP ou saldo exato espontaneamente. Saldo negativo não autoriza grosseria automática nem novas punições: não continue tirando cookies em sequência; só proponha/performe perda quando a interação atual justificar claramente, respeitando os cooldowns e regras da economia.")
            rag_context = "\n\n".join(part for part in [rag_context, "**CONTEXTO SOCIAL, TAGS, RPG E ECONOMIA (não recitar):**\n" + "\n".join(tag_context_parts)] if part.strip())
        logging.debug(
            "[Gemini] Contextos montados channel=%s author=%s chat=%s memory=%s web=%s total_chars=%s",
            channel,
            author,
            bool(chat_context_str),
            bool(memory_context),
            bool(web_context),
            len(rag_context),
        )

        # Monta Prompt Principal
        prompt = self._build_final_prompt(
            rag_context=rag_context,
            user_query=query,
            injection_context=injection_context,
            mention_context=mention_context,
            economy_context=economy_context,
            live_context=live_context,
        )
        logging.debug(
            "[Gemini] context_injection channel=%s author=%s payload=%s live_context=%s",
            channel,
            author,
            injection_context or {},
            bool(live_context),
        )
        
        try:
            # 1. TENTATIVA NORMAL
            generated = self._generate_safe(channel, prompt)
            
            # 2. RETRY (SEM BUSCA)
            if generated == "__SAFETY_BLOCK__" and performed_search:
                logging.warning("[Gemini] Bloqueio com Web. Tentando sem busca...")
                fallback_rag_context = "\n\n".join([ctx for ctx in [chat_context_str, memory_context] if ctx.strip()])
                fallback_prompt = self._build_final_prompt(
                    rag_context=fallback_rag_context,
                    user_query=query,
                    injection_context=injection_context,
                    mention_context=mention_context,
                    economy_context=economy_context,
                    live_context=live_context,
                )
                generated = self._generate_safe(channel, fallback_prompt)

            # 3. RETRY (DESVIO CRIATIVO CONTEXTUALIZADO)
            if generated == "__SAFETY_BLOCK__":
                logging.info(f"[Gemini] Bloqueio persistente. Tentando gerar desculpa criativa sobre: {query[:20]}...")
                generated = self._generate_creative_deflection(channel, author)

            # 4. FALLBACK FINAL (ESTÁTICO)
            if generated == "__SAFETY_BLOCK__" or not generated:
                logging.info("[Gemini] Falha total na criatividade. Usando resposta estática.")
                generated = random.choice(self.static_safety_responses)

        except Exception as e:
            logging.error(f"[ERROR] Falha crítica: {e}")
            generated = "O portal está instável. Sadge"

        # Limpeza e pós-processamento
        generated = self._clean_response(generated)
        generated = self._maybe_apply_glitch(generated, query, channel)
        if self.cookie_system:
            if disable_cookie_actions:
                # Chamadas utilitárias como *cookie não podem executar recompensas
                # econômicas sugeridas pelo modelo; somente o código da feature credita.
                generated = self.cookie_system.strip_cookie_commands(generated)
            else:
                generated = self._apply_cookie_command_guard(
                    generated_text=generated,
                    user_query=query,
                    channel=channel,
                    author=author,
                    bypass_cooldown=bypass_cookie_penalty_cooldown,
                )
                has_cookie_command = bool(self.cookie_system.COOKIE_COMMAND_PATTERN.search(generated or ""))
                if allow_cookie_actions or has_cookie_command:
                    # Sempre converte tags de cookie em texto humano para nunca vazar comando cru no chat.
                    generated = self.cookie_system.process_ai_response(generated, current_user=author)
                else:
                    generated = self.cookie_system.strip_cookie_commands(generated)

        # Salva e Retorna
        if generated and "Sadge" not in generated:
            # Não salva memórias de bloqueios estáticos nem conversa crua sem valor duradouro.
            if generated not in self.static_safety_responses and memory_mgr:
                memory = extract_user_memory(channel, author, query, generated)
                if is_persistable_memory(memory):
                    memory_summary = memory["summary"]
                    ttl_days = memory.get("ttl_days")
                    if ttl_days:
                        memory_summary = f"{memory_summary} (validade sugerida: {ttl_days} dias)"
                    memory_mgr.save_user_memory(
                        channel,
                        author,
                        f"[{memory['memory_type']}] {memory_summary}",
                        "",
                    )
                    logging.debug(
                        "[Gemini] Memória extraída channel=%s author=%s type=%s confidence=%.2f",
                        channel,
                        author,
                        memory.get("memory_type"),
                        float(memory.get("confidence", 0.0)),
                    )
                else:
                    logging.debug(
                        "[Gemini] Interação ignorada pela extração de memória channel=%s author=%s type=%s confidence=%s",
                        channel,
                        author,
                        memory.get("memory_type"),
                        memory.get("confidence"),
                    )
            
            if author.lower() == "system": return generated
            return f"@{author}, {generated}"
        else:
            return f"@{author}, Meow. O portal está com lag. 😸"

    def _has_explicit_debt_trigger(self, text: str) -> bool:
        if not text:
            return False

        debt_pattern = re.compile(
            r"\b(d[íi]vida|devedor|devedora|devedores|devendo|devo|deve|debt|owe|owing)\b",
            flags=re.IGNORECASE,
        )
        return bool(debt_pattern.search(text))

    def _apply_cookie_command_guard(
        self,
        generated_text: str,
        user_query: str,
        channel: str,
        author: str,
        bypass_cooldown: bool = False,
    ) -> str:
        """
        Limita punições a uma por alvo a cada 24 horas, independentemente do canal
        ou de quem provocou a resposta.
        """
        if not generated_text:
            return generated_text

        matches = self.cookie_system.COOKIE_COMMAND_PATTERN.findall(generated_text)
        if not matches:
            return generated_text

        take_target = next(
            (user.lower() for action, user, _ in matches if action.upper() == "TAKE"),
            None,
        )
        key = take_target or author.lower()
        now = time.time()
        state = self._cookie_guard_state.get(
            key,
            {
                "last_debt_mention_ts": 0,
                "last_take_ts": 0,
                "last_valid_trigger_ts": 0,
            },
        )

        has_debt_trigger = self._has_explicit_debt_trigger(user_query)
        if has_debt_trigger:
            state["last_debt_mention_ts"] = now
            state["last_valid_trigger_ts"] = now

        if not take_target:
            self._cookie_guard_state[key] = state
            return generated_text

        if bypass_cooldown:
            logging.debug(
                "[Gemini] Cookie guard liberou TAKE com bypass de cooldown channel=%s target=%s",
                channel,
                take_target,
            )
            return generated_text

        debt_mention_recent = (now - state["last_debt_mention_ts"]) < self.COOKIE_PENALTY_COOLDOWN_SECONDS
        recent_take_without_new_trigger = (
            (now - state["last_take_ts"]) < self.COOKIE_PENALTY_COOLDOWN_SECONDS
            and not has_debt_trigger
        )

        if debt_mention_recent or recent_take_without_new_trigger:
            logging.info(
                "[Gemini] Cookie guard bloqueou TAKE repetitivo channel=%s target=%s debt_recent=%s take_recent=%s",
                channel,
                take_target,
                debt_mention_recent,
                recent_take_without_new_trigger,
            )
            sanitized = self.cookie_system.strip_cookie_commands(generated_text)
            self._cookie_guard_state[key] = state
            return sanitized

        state["last_take_ts"] = now
        self._cookie_guard_state[key] = state
        return generated_text

    def _maybe_apply_glitch(self, generated, user_query, channel):
        if not generated or "*glitch*" in generated:
            return generated

        if not self.alternative_personalities:
            logging.debug("[Gemini] glitch_skip reason=no_alternative_personalities")
            return generated

        roll = random.random()
        if roll >= self.glitch_chance:
            logging.debug("[Gemini] glitch_skip roll=%.4f chance=%.4f", roll, self.glitch_chance)
            return generated

        selected = random.choice(self.alternative_personalities)
        logging.debug("[Gemini] glitch_apply selected=%s", selected.get("name"))
        glitch_text = self._generate_glitch_persona_text(channel, selected, user_query)
        if not glitch_text:
            return generated

        midpoint = max(1, len(generated) // 2)
        left_slice = generated[:midpoint].rstrip()
        right_slice = generated[midpoint:].lstrip()

        if not left_slice or not right_slice:
            return f"{generated} *glitch* {glitch_text} *glitch*"

        return f"{left_slice} *glitch* {glitch_text} *glitch* {right_slice}"

    def _generate_glitch_persona_text(self, channel, personality, user_query):
        fallback = f"[{personality['name'].upper()}] REALIDADE REESCRITA" 
        prompt = f"""
        Você vai gerar APENAS um trecho curto para um glitch de roleplay.
        Personalidade alternativa: {personality['name']}.
        Descrição: {personality['description']}.
        Contexto da mensagem do usuário: {user_query}

        Regras:
        - Responda em UMA frase curta.
        - Escreva em CAIXA ALTA.
        - Não use markdown, aspas ou asteriscos.
        - Foque no estilo da personalidade alternativa.
        - Não use emotes no glitch
        """
        try:
            current_model = self._get_model_for_channel(channel)
            response = current_model.generate_content(
                prompt,
                generation_config={"temperature": 1.0, "max_output_tokens": 80},
            )
            if response.candidates and self._is_stop_finish(response.candidates[0].finish_reason):
                text = response.text.strip().upper()
                text = re.sub(r"\s+", " ", text)
                return text if text else fallback
        except Exception as e:
            logging.warning(f"[Gemini] Falha ao gerar texto de glitch: {e}")

        return fallback

    def _generate_creative_deflection(self, channel, author, original_query=None):
        """
        Gera uma desculpa criativa sem ler a pergunta original (para evitar bloqueio duplo).
        """
        prompt = f"""
        [MODO DE SEGURANÇA / IMPERATRIZ GLORPINIA]
        Você é a Glorpinia. O usuário @{author} disse algo que seus protocolos bloquearam (eu não vou te mostrar o que foi para sua segurança).
        
        SUA MISSÃO:
        Invente uma desculpa ENGRAÇADA, CÍNICA ou ABSURDA sobre por que você não vai responder.
        
        Ideias:
        - Diga que sua "Placa de Moralidade" deu tela azul.
        - Culpe a censura da Federação Galática.
        - Diga que isso custaria 1 milhão de cookies e ele é pobre.
        - Diga que prefere lamber o próprio cotovelo a falar disso.
        - Aja como se fosse superior demais para esse assunto.
        
        Resposta (seja breve, máx 1 frase, sem emote):
        """
        
        try:
            current_model = self._get_model_for_channel(channel)
            response = current_model.generate_content(
                prompt, 
                generation_config={"temperature": 0.9} 
            )
            
            if response.candidates and self._is_stop_finish(response.candidates[0].finish_reason):
                return response.text.strip()
            else:
                return "__SAFETY_BLOCK__"
        except:
            return "__SAFETY_BLOCK__"

    def _build_final_prompt(
        self,
        rag_context,
        user_query,
        injection_context=None,
        mention_context=None,
        economy_context=None,
        live_context=None,
    ):
        """Monta prompt final via camada de injeção de contexto."""
        injection_context = injection_context or {}
        return build_context_prompt(
            persona_profile=self.base_profile,
            mood=injection_context.get("mood"),
            drama_state=injection_context.get("drama_state"),
            memory_loop=injection_context.get("memory_loop"),
            social_memory=injection_context.get("social_memory"),
            rag_context=rag_context,
            chat_message=user_query,
            mention_context=mention_context,
            economy_context=economy_context,
            live_context=live_context,
        )

    def _generate_safe(self, channel, prompt):
        try:
            current_model = self._get_model_for_channel(channel)
            response = current_model.generate_content(prompt)
            
            if not response.candidates: return None
            
            reason = response.candidates[0].finish_reason
            if self._is_stop_finish(reason) and response.candidates[0].content.parts:
                return response.text.strip()
            
            logging.warning(f"[Gemini] Bloqueio detectado. Reason: {reason}")
            return "__SAFETY_BLOCK__"
            
        except Exception as e:
            logging.warning(f"[Gemini] Erro safe gen: {e}")
            return None

    def _should_search(self, query):
        prompt = f"""
        Analise a mensagem abaixo e responda APENAS "SIM" ou "NÃO".
        O usuário está perguntando sobre um fato objetivo, notícia recente, definição técnica, data histórica ou algo que requer conhecimento externo?
        Se for papo furado, opinião, piada interna ou cumprimento, responda NÃO.
        Mensagem: {query}
        """
        try:
            res = self.analysis_model.generate_content(prompt)
            return "SIM" in res.text.strip().upper()
        except: return False

    def _generate_search_query(self, user_message):
        prompt = f"Transforme em query de busca Google simples:\nInput: {user_message}\nOutput:"
        try:
            res = self.analysis_model.generate_content(prompt, generation_config={"temperature": 0.1})
            return res.text.strip()
        except: return user_message

    def summarize_chat_topic(self, text_input: str) -> str:
        if not text_input or len(text_input) < 5: return "nada"
        prompt = f"Identifique o tópico principal (max 5 palavras):\n{text_input}"
        try:
            res = self.analysis_model.generate_content(prompt)
            return res.text.strip()
        except: return "algo aleatório"

    def _clean_response(self, generated):
        if not generated: return ""
        generated = generated.strip()
        
        # Remove blocos de contexto internos (RAG, Web, etc)
        generated = re.sub(r'\*\*(CONTEXTO APRENDIDO|HISTÓRICO RECENTE|CONTEXTO DA INTERNET)\*\*.*?\*RESPOSTA\*:?\s?', '', generated, flags=re.IGNORECASE | re.DOTALL).strip()
        generated = re.sub(r'(\*\*ESPACO DE EMOTES\*\*|\*\*ESPACO APRENDIDO\*\*):?.*?\s?', '', generated, flags=re.IGNORECASE | re.DOTALL).strip()
        
        # Remove menções ao sistema (ex: "@system:", "@system", "system:")
        generated = re.sub(r'@?system\b[:,\s]*', '', generated, flags=re.IGNORECASE)

        # Substitui < > por ( ) para não perder roleplays
        generated = generated.replace('<', '(').replace('>', ')')
        
        # Remove tags HTML transformadas em parênteses (com ou sem barra /)
        generated = re.sub(r'\((/?)(blockquote|b|i|strong|em|br|p|div|span|pre|code)\)', '', generated, flags=re.IGNORECASE)

        # Remove aspas em volta da frase inteira
        if generated.startswith('"') and generated.endswith('"'):
            generated = generated[1:-1]
            
        # Remove markdown de código
        generated = generated.replace("```", "").replace("`", "")

        return generated.strip()
    
    def request_pure_analysis(self, prompt):
        """
        Realiza uma solicitação ao modelo de análise
        """
        try:
            logging.info("[Analysis] Solicitando análise (Modo Livre)...")
            
            response = self.analysis_model.generate_content(prompt)

            if not response.candidates:
                return "MrDestructoid **GL-0RP5:** Sem resposta. Comentário adicional: sem comentários"

            candidate = response.candidates[0]
            reason = candidate.finish_reason

            if self._is_stop_finish(reason):
                return response.text.strip()
            
            if self._is_safety_finish(reason):
                logging.warning(f"[Analysis] Bloqueio de Segurança Padrão.")
                return "⚠️ **GL-0RP5:** *Acesso Negado.* Comentário adicional: seje menos."

            return f"MrDestructoid **GL-0RP5:** Erro desconhecido ({reason})."

        except Exception as e:
            logging.error(f"[Analysis] Erro crítico: {e}")
            return "MrDestructoid **GL-0RP5:** Falha crítica. Comentário adicional: deu ruim paizão"

    def request_rpg_narration(self, prompt):
        """
        Gera narração RPG com tratamento robusto de erros e segurança.
        """
        try:
            generation_config = {
                "temperature": 0.8, 
            }
            
            forced_safety = [
                {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
                {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
                {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
                {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
            ]

            response = self.analysis_model.generate_content(
                prompt,
                generation_config=generation_config,
                safety_settings=forced_safety
            )

            if not response.candidates:
                return "*afinando o alaúde* (Erro de conexão)..."

            candidate = response.candidates[0]
            reason = candidate.finish_reason

            if self._is_stop_finish(reason):
                return response.text.strip()
            
            if self._is_safety_finish(reason):
                logging.warning(f"[RPG] Bloqueio (Reason 2).")
                return "As lendas sobre este feito são proibidas pelos Deuses do Conteúdo!"

            return "A barda esqueceu a letra da música."

        except Exception as e:
            logging.error(f"[RPG Client] Erro: {e}")
            return "A barda bebeu demais e desmaiou no palco."

        except Exception as e:
            logging.error(f"[RPG Client] Erro: {e}")
            return "A barda bebeu demais e desmaiou."
