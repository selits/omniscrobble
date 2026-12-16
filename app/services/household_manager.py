import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

try:
    from app.config import Config
    from app.plex_parser import ParsedMedia
    from app.services.atomic_writer import atomic_write_json
    from app.services.cowatch_manager import CowatchManager
except ImportError:
    from atomic_writer import atomic_write_json
    from config import Config
    from cowatch_manager import CowatchManager
    from plex_parser import ParsedMedia

logger = logging.getLogger("household_manager")

LEGACY_COWATCH_RULE_ID = "legacy_cowatch"


@dataclass(frozen=True)
class HouseholdRoutingResult:
    """Unified routing decision across legacy CO_WATCH_* config and custom household rules."""

    eligible: bool
    reason: str
    targets: tuple[str, ...]
    matched_rule_ids: tuple[str, ...]
    source: str  # "override" | "legacy_cowatch" | "household_rule" | "combined" | "none"


class HouseholdManager(CowatchManager):
    """Manages multi-tenant household routing rules beyond 2-user co-watching.

    Maintains backward compatibility with traditional CO_WATCH_* settings
    while providing granular routing based on player/device, media type, and shows.
    """

    def __init__(
        self,
        config: type[Config] = Config,
        *,
        shared_movie_matcher: Optional[Callable[..., Optional[str]]] = None,
    ):
        super().__init__(config=config, shared_movie_matcher=shared_movie_matcher)
        self.rules_file: Path = getattr(
            config,
            "HOUSEHOLD_RULES_DATA_FILE",
            getattr(config, "BASE_DIR", Path(".")) / "data" / "household_rules.json",
        )
        self._rules: list[dict[str, Any]] = []
        self._load_rules()

    def _load_rules(self) -> None:
        """Load household routing rules from persistent JSON file."""
        if not self.rules_file.exists():
            self._rules = []
            return

        try:
            with open(self.rules_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    cleaned_rules = []
                    for r in data:
                        if isinstance(r, dict):
                            raw_id = str(r.get("id") or "").strip()
                            if raw_id == LEGACY_COWATCH_RULE_ID:
                                rule_id = f"rule_{uuid.uuid4().hex[:8]}"
                                logger.warning(
                                    "Remapping reserved legacy rule id '%s' in %s to '%s'",
                                    LEGACY_COWATCH_RULE_ID,
                                    self.rules_file,
                                    rule_id,
                                )
                            else:
                                rule_id = raw_id or f"rule_{uuid.uuid4().hex[:8]}"
                            name = str(r.get("name") or "Routing Rule").strip()
                            targets = [str(t).strip() for t in (r.get("targets") or []) if str(t).strip()]
                            devices = [str(d).strip() for d in (r.get("devices") or []) if str(d).strip()]
                            shows = [str(s).strip() for s in (r.get("shows") or []) if str(s).strip()]
                            media_types = [
                                str(m).strip().lower() for m in (r.get("media_types") or []) if str(m).strip()
                            ]
                            enabled = bool(r.get("enabled", True))
                            cleaned_rules.append(
                                {
                                    "id": rule_id,
                                    "name": name,
                                    "targets": targets,
                                    "devices": devices,
                                    "shows": shows,
                                    "media_types": media_types,
                                    "enabled": enabled,
                                }
                            )
                    self._rules = cleaned_rules
                else:
                    self._rules = []
        except Exception as e:
            logger.error(f"Error loading household rules from {self.rules_file}: {e}")
            self._rules = []

    def _save_rules(self) -> None:
        """Persist current household routing rules to disk."""
        try:
            atomic_write_json(self.rules_file, self._rules)
        except Exception as e:
            logger.error(f"Error saving household rules to {self.rules_file}: {e}")

    def get_rules(self) -> list[dict[str, Any]]:
        """Return the current list of household routing rules."""
        return [dict(r) for r in self._rules]

    def add_rule(
        self,
        name: str,
        targets: list[str],
        devices: Optional[list[str]] = None,
        shows: Optional[list[str]] = None,
        media_types: Optional[list[str]] = None,
        enabled: bool = True,
        rule_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Add a new household routing rule."""
        cleaned_rule_id = (rule_id or "").strip()
        if cleaned_rule_id == LEGACY_COWATCH_RULE_ID:
            raise ValueError(f"Rule ID '{LEGACY_COWATCH_RULE_ID}' is reserved for default Co-Watch settings")
        rid = cleaned_rule_id or f"rule_{uuid.uuid4().hex[:8]}"
        clean_name = name.strip() or f"Rule {len(self._rules) + 1}"
        clean_targets = [t.strip() for t in targets if t and t.strip()]
        clean_devices = [d.strip() for d in (devices or []) if d and d.strip()]
        clean_shows = [s.strip() for s in (shows or []) if s and s.strip()]
        clean_types = [m.strip().lower() for m in (media_types or []) if m and m.strip()]

        rule = {
            "id": rid,
            "name": clean_name,
            "targets": clean_targets,
            "devices": clean_devices,
            "shows": clean_shows,
            "media_types": clean_types,
            "enabled": bool(enabled),
        }
        self._rules.append(rule)
        self._save_rules()
        logger.info(f"Added household routing rule '{clean_name}' (id: {rid}) targeting {clean_targets}")
        return dict(rule)

    def update_rule(self, rule_id: str, updates: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Update an existing household routing rule by ID."""
        if rule_id == LEGACY_COWATCH_RULE_ID:
            return None
        for rule in self._rules:
            if rule["id"] == rule_id:
                if "name" in updates:
                    rule["name"] = str(updates["name"]).strip()
                if "targets" in updates and isinstance(updates["targets"], list):
                    rule["targets"] = [str(t).strip() for t in updates["targets"] if str(t).strip()]
                if "devices" in updates and isinstance(updates["devices"], list):
                    rule["devices"] = [str(d).strip() for d in updates["devices"] if str(d).strip()]
                if "shows" in updates and isinstance(updates["shows"], list):
                    rule["shows"] = [str(s).strip() for s in updates["shows"] if str(s).strip()]
                if "media_types" in updates and isinstance(updates["media_types"], list):
                    rule["media_types"] = [str(m).strip().lower() for m in updates["media_types"] if str(m).strip()]
                if "enabled" in updates:
                    rule["enabled"] = bool(updates["enabled"])
                self._save_rules()
                logger.info(f"Updated household routing rule '{rule['name']}' (id: {rule_id})")
                return dict(rule)
        return None

    def delete_rule(self, rule_id: str) -> bool:
        """Remove a household routing rule by ID."""
        if rule_id == LEGACY_COWATCH_RULE_ID:
            return False
        initial_len = len(self._rules)
        self._rules = [r for r in self._rules if r["id"] != rule_id]
        if len(self._rules) < initial_len:
            self._save_rules()
            logger.info(f"Deleted household routing rule id: {rule_id}")
            return True
        return False

    def toggle_rule(self, rule_id: str) -> Optional[bool]:
        """Toggle active state of a household routing rule."""
        if rule_id == LEGACY_COWATCH_RULE_ID:
            return None
        for rule in self._rules:
            if rule["id"] == rule_id:
                rule["enabled"] = not rule["enabled"]
                self._save_rules()
                logger.info(f"Toggled household routing rule '{rule['name']}' to enabled={rule['enabled']}")
                return rule["enabled"]
        return None

    def _is_matching_show_list(self, show_title: Optional[str], allowed_shows: list[str]) -> bool:
        """Check if show matches any item in the allowed list using normalization."""
        if not show_title or not allowed_shows:
            return False
        normalized_input = self._normalize(show_title)
        for s in allowed_shows:
            if s == "*" or self._normalize(s) == normalized_input:
                return True
        return False

    def get_legacy_cowatch_rule(self) -> Optional[dict[str, Any]]:
        """Project legacy CO_WATCH_* configuration into a read-only canonical routing rule."""
        partner = str(getattr(self.config, "CO_WATCH_USER", "") or "").strip()
        if not partner:
            return None
        movies_enabled = bool(getattr(self.config, "CO_WATCH_MOVIES", False))
        return {
            "id": LEGACY_COWATCH_RULE_ID,
            "name": "Default Co-Watch Partner",
            "targets": [partner],
            "devices": self.get_devices(),
            "shows": self.get_shows(),
            "media_types": ["episode", "movie"] if movies_enabled else ["episode"],
            "movies_enabled": movies_enabled,
            "enabled": True,
            "source": "legacy_cowatch",
            "read_only": True,
        }

    def get_effective_rules(self) -> list[dict[str, Any]]:
        """Return projected default partner rule plus custom household rules in evaluation order."""
        effective: list[dict[str, Any]] = []
        legacy = self.get_legacy_cowatch_rule()
        if legacy is not None:
            effective.append(legacy)
        for rule in self.get_rules():
            projected = dict(rule)
            projected["source"] = "household_rule"
            projected["read_only"] = False
            effective.append(projected)
        return effective

    def _evaluate_custom_rule(
        self,
        rule: dict[str, Any],
        media: ParsedMedia,
        *,
        playing_user: str,
        session_override: Optional[str] = None,
    ) -> list[str]:
        """Evaluate one persisted household rule and return eligible non-self target usernames."""
        if not rule.get("enabled", True):
            return []

        allowed_devices = [d.strip().lower() for d in rule.get("devices", []) if d.strip()]
        if (
            not (media.media_type == "movie" and session_override == "include")
            and allowed_devices
            and "*" not in allowed_devices
        ):
            media_player = (media.player or "").strip().lower()
            media_device = (media.device or "").strip().lower()
            if not any(d in (media_player, media_device) for d in allowed_devices):
                return []

        allowed_types = [m.strip().lower() for m in rule.get("media_types", []) if m.strip()]
        if allowed_types and "*" not in allowed_types:
            m_type = (media.media_type or "").strip().lower()
            if m_type not in allowed_types:
                return []

        allowed_shows = [s.strip() for s in rule.get("shows", []) if s.strip()]
        if allowed_shows and "*" not in allowed_shows:
            if media.media_type == "episode":
                show_name = media.show_title or media.title or ""
                if not self._is_matching_show_list(show_name, allowed_shows):
                    return []
            else:
                return []

        matched: list[str] = []
        for target in rule.get("targets", []):
            clean = str(target).strip()
            if clean and clean.lower() != playing_user:
                matched.append(clean)
        return matched

    def evaluate_routing(
        self,
        media: ParsedMedia,
        *,
        session_override: Optional[str] = None,
    ) -> HouseholdRoutingResult:
        """Evaluate legacy CO_WATCH_* and custom household rules under one unified precedence contract."""
        if media.media_type == "movie" and session_override == "exclude":
            return HouseholdRoutingResult(
                eligible=False,
                reason="Solo-only override for this movie session",
                targets=(),
                matched_rule_ids=(),
                source="override",
            )

        targets: list[str] = []
        matched_ids: list[str] = []
        matched_rule_names: list[str] = []
        legacy_matched = False
        playing_user = (media.username or "").strip().lower()

        legacy_eligible, legacy_reason = super().check_cowatch_eligibility(media, session_override=session_override)
        if legacy_eligible and self.config.CO_WATCH_USER:
            partner = self.config.CO_WATCH_USER.strip()
            if partner and partner.lower() != playing_user:
                targets.append(partner)
                matched_ids.append(LEGACY_COWATCH_RULE_ID)
                legacy_matched = True

        for rule in self._rules:
            rule_targets = self._evaluate_custom_rule(
                rule, media, playing_user=playing_user, session_override=session_override
            )
            if not rule_targets:
                continue
            matched_ids.append(str(rule.get("id") or "household_rule"))
            matched_rule_names.append(str(rule.get("name") or "Routing Rule"))
            for target in rule_targets:
                if not any(existing.lower() == target.lower() for existing in targets):
                    targets.append(target)

        if matched_ids:
            if legacy_matched and matched_rule_names:
                source = "combined"
                reason = f"{legacy_reason}; household rule: {', '.join(matched_rule_names)}"
            elif legacy_matched:
                source = "legacy_cowatch"
                reason = legacy_reason
            else:
                source = "household_rule"
                reason = f"Household rule: {', '.join(matched_rule_names)}"
            return HouseholdRoutingResult(
                eligible=True,
                reason=reason,
                targets=tuple(targets),
                matched_rule_ids=tuple(matched_ids),
                source=source,
            )

        fallback_reason = (
            legacy_reason if self.config.CO_WATCH_USER or not self._rules else "No household routing rule matched"
        )
        return HouseholdRoutingResult(
            eligible=False,
            reason=fallback_reason,
            targets=(),
            matched_rule_ids=(),
            source="none",
        )

    def check_cowatch_eligibility(
        self,
        media: ParsedMedia,
        *,
        session_override: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Evaluate unified Co-Watch and household routing eligibility, returning (eligible, reason)."""
        decision = self.evaluate_routing(media, session_override=session_override)
        return decision.eligible, decision.reason

    def resolve_targets(self, media: ParsedMedia, *, session_override: Optional[str] = None) -> list[str]:
        """Resolve all eligible secondary usernames across legacy Co-Watch and household routing rules."""
        return list(self.evaluate_routing(media, session_override=session_override).targets)

    def get_status(self) -> dict[str, Any]:
        """Return the current co-watching and household routing status summary."""
        status = super().get_status()
        status["household_rules"] = self.get_rules()
        status["effective_rules"] = self.get_effective_rules()
        status["household_enabled"] = len(self.get_rules()) > 0 or bool(self.config.CO_WATCH_USER)
        return status


@lru_cache(maxsize=1)
def _legacy_default():
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return HouseholdManager()


def __getattr__(name):
    if name == "household_mgr":
        return _legacy_default()
    raise AttributeError(name)
