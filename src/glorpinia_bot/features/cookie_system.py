import sqlite3
import os
import threading
import time
import logging
import re

class CookieSystem:
    MAX_AI_COOKIE_PENALTY = 25
    COOKIE_COMMAND_PATTERN = re.compile(
        r"(?:\[{1,2}\s*)?COOKIE\s*:\s*(GIVE|TAKE)\s*:\s*@?([A-Za-z0-9_]+)\s*:\s*(\d+)(?:\s*\]{1,2})?",
        flags=re.IGNORECASE,
    )

    def __init__(self, bot):
        """
        Inicializa o sistema de cookies (moeda).
        'bot' é a instância principal do TwitchIRC.
        """
        print("[Feature] CookieSystem Initialized.")
        self.bot = bot
        self.db_path = "glorpinia_cookies.db"
        
        self.FORBIDDEN_NICKS = {
            "system", "usuario", "user", "usuário", "você", "eu", "everyone", "here", "chat",
            "pokemoncommunitygame", "streamelements", "nightbot", 
            "wizebot", "creatisbot", "own3d"
        }

        self._initialize_db()
        self._cleanup_forbidden_users()
        self.timer_running = True
        self.last_bonus_time = 0
        
        if self.bot:
            self.thread = threading.Thread(target=self._daily_bonus_thread, daemon=True)
            self.thread.start()

    def _initialize_db(self):
        """Cria a tabela de cookies se ela não existir."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                c.execute("""
                    CREATE TABLE IF NOT EXISTS user_cookies (
                        user_nick TEXT PRIMARY KEY,
                        cookie_count INTEGER NOT NULL DEFAULT 0
                    )
                """)
                conn.commit()
        except Exception as e:
            logging.error(f"[CookieSystem] Falha ao inicializar o banco de dados: {e}")

    def _cleanup_forbidden_users(self):
        """Remove usuários proibidos que já estejam no banco de dados."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                # Cria uma string de placeholders (?, ?, ?)
                placeholders = ', '.join('?' for _ in self.FORBIDDEN_NICKS)
                query = f"DELETE FROM user_cookies WHERE user_nick IN ({placeholders})"
                c.execute(query, list(self.FORBIDDEN_NICKS))
                deleted_count = c.rowcount
                conn.commit()
            
            if deleted_count > 0:
                logging.info(f"[CookieSystem] Limpeza: Removidos {deleted_count} bots/usuários proibidos do banco de dados.")
        except Exception as e:
            logging.error(f"[CookieSystem] Falha na limpeza de usuários proibidos: {e}")

    def stop_thread(self):
        """Sinaliza para o thread parar (usado no shutdown)."""
        self.timer_running = False
    
    def _is_nick_valid(self, nick: str) -> bool:
        """Retorna False se o nick estiver na lista negra ou for inválido."""
        if not nick: return False
        clean = nick.lower().strip().replace("@", "")
        if clean in self.FORBIDDEN_NICKS:
            # logging.warning(f"[CookieSystem] Transação ignorada para: '{clean}'")
            return False
        return True

    def _daily_bonus_thread(self):
        """Thread que concede 5 cookies a todos no DB a cada 24h."""
        self.last_bonus_time = time.time()
        
        while self.timer_running:
            time.sleep(3600) 
            
            now = time.time()
            if (now - self.last_bonus_time) > 86400: 
                logging.info("[CookieSystem] Aplicando bônus diário de 5 cookies...")
                try:
                    with sqlite3.connect(self.db_path) as conn:
                        c = conn.cursor()
                        c.execute("SELECT user_nick FROM user_cookies")
                        bonus_users = [row[0] for row in c.fetchall()]
                        c.execute("UPDATE user_cookies SET cookie_count = cookie_count + 5")
                        conn.commit()
                    for bonus_nick in bonus_users:
                        if bonus_nick != self.bot.auth.bot_nick.lower() and self._is_nick_valid(bonus_nick):
                            self._award_rpg_cookie_xp(bonus_nick, 5, gained=True)
                    self.last_bonus_time = now
                    logging.info("[CookieSystem] Bônus diário aplicado (+5 cookies e +5 XP por usuário elegível).")
                except Exception as e:
                    logging.error(f"[CookieSystem] Falha ao aplicar bônus diário: {e}")

    def _check_or_create_user(self, nick: str):
        """Garante que um usuário exista no DB. (Interno)"""
        if not self._is_nick_valid(nick): return
        
        nick = nick.lower()
        try:
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                c.execute("INSERT OR IGNORE INTO user_cookies (user_nick, cookie_count) VALUES (?, 0)", (nick,))
                conn.commit()
        except Exception as e:
            logging.error(f"[CookieSystem] Falha ao checar/criar usuário {nick}: {e}")

    def get_cookies(self, nick: str) -> int:
        """Busca a contagem de cookies de um usuário."""
        nick = nick.lower()
        
        try:
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                c.execute("SELECT cookie_count FROM user_cookies WHERE user_nick = ?", (nick,))
                result = c.fetchone()
                return result[0] if result else 0
        except Exception as e:
            logging.error(f"[CookieSystem] Falha ao buscar cookies para {nick}: {e}")
            return 0

    def get_leaderboard(self, limit=5):
        """
        Retorna os top N usuários com mais cookies, EXCLUINDO o próprio bot e proibidos.
        """
        try:
            bot_nick = self.bot.auth.bot_nick.lower()
            forbidden_placeholders = ','.join(['?'] * len(self.FORBIDDEN_NICKS))
            query_args = [bot_nick] + list(self.FORBIDDEN_NICKS) + [limit]
            
            query = f"""
                SELECT user_nick, cookie_count 
                FROM user_cookies 
                WHERE user_nick != ? 
                AND user_nick NOT IN ({forbidden_placeholders})
                ORDER BY cookie_count DESC 
                LIMIT ?
            """
            
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                c.execute(query, query_args)
                return c.fetchall()
        except Exception as e:
            logging.error(f"[CookieSystem] Falha ao buscar leaderboard: {e}")
            return []
        
    def get_debt_leaderboard(self, limit=5):
        """
        Retorna os maiores devedores (cookies negativos).
        """
        try:
            bot_nick = self.bot.auth.bot_nick.lower()
            forbidden_placeholders = ','.join(['?'] * len(self.FORBIDDEN_NICKS))
            query_args = [bot_nick] + list(self.FORBIDDEN_NICKS) + [limit]
            
            query = f"""
                SELECT user_nick, cookie_count 
                FROM user_cookies 
                WHERE user_nick != ? 
                AND user_nick NOT IN ({forbidden_placeholders})
                AND cookie_count < 0
                ORDER BY cookie_count ASC 
                LIMIT ?
            """
            
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                c.execute(query, query_args)
                return c.fetchall()
        except Exception as e:
            logging.error(f"[CookieSystem] Falha ao buscar leaderboard de dívidas: {e}")
            return []

    def _award_rpg_cookie_xp(self, nick, amount, gained=True):
        manager = getattr(self.bot, "user_rpg", None)
        if not manager:
            return
        event = manager.record_cookie_change(nick, amount, gained=gained)
        if not event or not event.get("leveled"):
            return
        profile = event.get("profile") or {}
        channel = profile.get("last_channel")
        if channel and self.bot.is_feature_enabled(channel, "comment"):
            self.bot.send_level_up_notice(channel, nick, event["level"])

    def add_cookies(self, nick: str, amount_to_add: int, award_xp: bool = False) -> bool:
        """Adiciona cookies a um usuário.

        XP é desativado por padrão. Use award_xp=True somente em recompensas
        confiáveis do bot (ex.: *cookie e presentes emitidos pelo próprio bot).

        Retorna True se os cookies foram creditados (mesmo que o XP associado falhe) e False caso contrário.
        """
        if not self._is_nick_valid(nick) or not isinstance(amount_to_add, int) or amount_to_add <= 0:
            return False

        nick = nick.lower()
        self._check_or_create_user(nick)
        credited = False
        try:
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                c.execute("UPDATE user_cookies SET cookie_count = cookie_count + ? WHERE user_nick = ?", (amount_to_add, nick))
                conn.commit()
            credited = True
            logging.info(f"[CookieSystem] +{amount_to_add} cookies para {nick}.")
            if award_xp:
                self._award_rpg_cookie_xp(nick, amount_to_add, gained=True)
        except Exception as e:
            logging.error(f"[CookieSystem] Falha ao adicionar cookies para {nick}: {e}")
        return credited

    def remove_cookies(self, nick: str, amount_to_remove: int, award_xp: bool = False) -> int:
        """
        Remove no máximo o saldo positivo disponível e transfere o valor para o bot.
        Nunca cria nem aumenta dívidas. Retorna a quantidade efetivamente removida.
        award_xp permanece apenas por compatibilidade; perdas nunca concedem XP.
        """
        if (
            not self._is_nick_valid(nick)
            or not isinstance(amount_to_remove, int)
            or amount_to_remove <= 0
        ):
            return 0

        nick = nick.lower()
        bot_nick = self.bot.auth.bot_nick.lower()
        if nick == bot_nick:
            return 0

        self._check_or_create_user(nick)
        self._check_or_create_user(bot_nick)

        try:
            with sqlite3.connect(self.db_path, timeout=10) as conn:
                c = conn.cursor()
                c.execute("BEGIN IMMEDIATE")
                c.execute("SELECT cookie_count FROM user_cookies WHERE user_nick = ?", (nick,))
                row = c.fetchone()
                balance = int(row[0]) if row else 0
                actual_amount = min(amount_to_remove, max(0, balance))
                if actual_amount <= 0:
                    conn.rollback()
                    logging.info(
                        "[CookieSystem] Remoção bloqueada nick=%s saldo=%s solicitado=%s.",
                        nick, balance, amount_to_remove,
                    )
                    return 0

                c.execute(
                    "UPDATE user_cookies SET cookie_count = cookie_count - ? WHERE user_nick = ? AND cookie_count >= ?",
                    (actual_amount, nick, actual_amount),
                )
                if c.rowcount != 1:
                    conn.rollback()
                    return 0
                c.execute(
                    "UPDATE user_cookies SET cookie_count = cookie_count + ? WHERE user_nick = ?",
                    (actual_amount, bot_nick),
                )
                conn.commit()
                logging.info(
                    "[CookieSystem] Removidos %s cookies de %s (solicitado=%s; saldo anterior=%s).",
                    actual_amount, nick, amount_to_remove, balance,
                )
                return actual_amount
        except Exception as e:
            logging.error("[CookieSystem] Falha ao remover/transferir cookies de %s: %s", nick, e)
            return 0

    def transfer_cookies(self, from_nick: str, to_nick: str, amount: int) -> bool:
        """Transfere cookies somente quando o remetente possui saldo suficiente."""
        if (
            not isinstance(amount, int)
            or amount <= 0
            or not self._is_nick_valid(from_nick)
            or not self._is_nick_valid(to_nick)
        ):
            return False

        from_nick = from_nick.lower()
        to_nick = to_nick.lower()
        if from_nick == to_nick:
            return False

        self._check_or_create_user(from_nick)
        self._check_or_create_user(to_nick)

        try:
            with sqlite3.connect(self.db_path, timeout=10) as conn:
                c = conn.cursor()
                c.execute("BEGIN IMMEDIATE")
                c.execute(
                    "UPDATE user_cookies SET cookie_count = cookie_count - ? "
                    "WHERE user_nick = ? AND cookie_count >= ?",
                    (amount, from_nick, amount),
                )
                if c.rowcount != 1:
                    conn.rollback()
                    logging.info(
                        "[CookieSystem] Transferência bloqueada: saldo insuficiente nick=%s solicitado=%s.",
                        from_nick, amount,
                    )
                    return False
                c.execute(
                    "UPDATE user_cookies SET cookie_count = cookie_count + ? WHERE user_nick = ?",
                    (amount, to_nick),
                )
                conn.commit()
            logging.info("[CookieSystem] Transferidos %s cookies de %s para %s.", amount, from_nick, to_nick)
            return True
        except Exception as e:
            logging.error("[CookieSystem] Falha ao transferir cookies de %s: %s", from_nick, e)
            return False

    def handle_interaction(self, nick: str):
        """Concede +1 cookie por interação."""
        if not self._is_nick_valid(nick): return 
        
        nick = nick.lower()
        try:
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                c.execute("""
                    INSERT INTO user_cookies (user_nick, cookie_count) VALUES (?, 1)
                    ON CONFLICT(user_nick) DO UPDATE SET cookie_count = cookie_count + 1
                """, (nick,))
                conn.commit()
            self._award_rpg_cookie_xp(nick, 1, gained=True)
        except Exception as e:
            logging.error(f"[CookieSystem] Falha ao dar cookie de interação para {nick}: {e}")
    
    def process_ai_response(self, text: str, current_user: str = None) -> str:
        """
        Analisa resposta, executa transações e previne exploits de altos valores.
        """
        if not text: return ""

        # Captura comandos válidos de cookie em qualquer ponto da resposta.
        # Isso evita vazamento quando a IA coloca texto depois da tag (ex: "[[COOKIE:TAKE:foo:10]] DinkDonk").
        matches = self.COOKIE_COMMAND_PATTERN.findall(text)

        feedback_parts = []
        # Uma única transação por resposta: evita multiplicar o limite usando várias tags.
        if len(matches) > 1:
            logging.warning("[AI-BANK] Resposta continha %s tags; somente a primeira será considerada.", len(matches))

        for action, user, amount_str in matches[:1]:
            try:
                action = action.upper()
                user = user.lower().strip()
                amount = int(amount_str)
                sign = "+"

                if amount <= 0:
                    continue

                if action == "GIVE":
                    manager = getattr(self.bot, "user_rpg", None)
                    get_limit = getattr(manager, "get_ai_cookie_transaction_limit", None)
                    max_transaction = get_limit(user) if callable(get_limit) else 999
                    if amount > max_transaction:
                        logging.warning(
                            "[AI-BANK] Recompensa acima do limite dinâmico nick=%s level_limit=%s requested=%s",
                            user, max_transaction, amount,
                        )
                        amount = max_transaction
                    # Recompensas legítimas: cada cookie concedido equivale a 1 XP.
                    applied = self.add_cookies(user, amount, award_xp=True)
                    sign = "+"
                    actual_amount = amount if applied else 0
                elif action == "TAKE":
                    # Penalidade limitada a 10% do saldo (mínimo 1), com teto absoluto
                    # de 25 cookies e sem possibilidade de saldo negativo.
                    balance = self.get_cookies(user)
                    penalty_limit = min(
                        self.MAX_AI_COOKIE_PENALTY,
                        max(1, balance // 10),
                        max(0, balance),
                    )
                    requested_amount = min(amount, penalty_limit)
                    actual_amount = self.remove_cookies(user, requested_amount)
                    sign = "-"
                else:
                    continue

                if actual_amount <= 0:
                    logging.info(
                        "[AI-BANK] Transação %s ignorada nick=%s saldo/limite insuficiente.",
                        action, user,
                    )
                    continue

                if current_user and user.lower() != current_user.lower():
                    feedback_parts.append(f"({sign}{actual_amount} 🍪 para {user})")
                else:
                    feedback_parts.append(f"({sign}{actual_amount} 🍪)")

            except Exception as e:
                logging.error(f"[AI-BANK] Erro ao processar transação: {e}")

        # Remove todas as tags de comando, mesmo quando aparecem no meio da mensagem.
        clean_text = self.strip_cookie_commands(text)
        
        clean_text = re.sub(r'(DAR|TIRAR|GIVE|TAKE|RECOMPENSA|PUNIÇÃO|AÇÃO|COMANDO|VALOR):\s*$', '', clean_text, flags=re.IGNORECASE).strip()

        clean_text = re.sub(r'\s+(o|a|os|as|de|da|do|em|por|para)$', '', clean_text, flags=re.IGNORECASE).strip()
        
        clean_text = re.sub(r'\s+', ' ', clean_text)
        
        if feedback_parts:
            clean_text += " " + " ".join(feedback_parts)
        
        return clean_text

    def strip_cookie_commands(self, text: str) -> str:
        """Remove tags/linhas de comando de cookie, inclusive formatos crus e variações malformadas."""
        if not text:
            return ""

        clean_text = self.COOKIE_COMMAND_PATTERN.sub("", text).strip()
        clean_text = re.sub(r"\b\[?\[?COOKIE\s*:\s*(GIVE|TAKE)\s*:?\s*$", "", clean_text, flags=re.IGNORECASE).strip()
        clean_text = re.sub(r"\b(DAR|TIRAR)\s+COOKIES\b", "", clean_text, flags=re.IGNORECASE).strip()
        clean_text = re.sub(r"`{1,3}\s*COOKIE[^`]*`{1,3}", "", clean_text, flags=re.IGNORECASE).strip()
        clean_text = clean_text.replace("`", "").strip()
        clean_text = re.sub(r"\s+", " ", clean_text).strip()
        return clean_text
