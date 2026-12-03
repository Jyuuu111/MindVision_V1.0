"""Integration check for settings mutations, using an isolated database and no provider requests."""
import hashlib
import os
import secrets
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.api import provider_routes, routes
from app.core import config
from app.db.models import AdminUser, Base, LoginSession
from app.db.session import get_db


class SettingsAccessTests(unittest.TestCase):
    def test_workers_observe_published_config_and_keep_launcher_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "runtime.env"
            initial = {"QUERY_ENGINE_MODEL_NAME": "original", "MEDIA_ENGINE_MODEL_NAME": "file-default"}
            env_file.write_text("QUERY_ENGINE_MODEL_NAME=original\nMEDIA_ENGINE_MODEL_NAME=file-default\n", encoding="utf-8")
            with patch.object(routes, "ENV_FILE", env_file), patch.object(config, "RUNTIME_ENV", env_file), \
                    patch.object(config, "_BOOTSTRAP_FILE", initial), \
                    patch.object(config, "_LAUNCH_ENV_KEYS", {"MEDIA_ENGINE_MODEL_NAME"}), \
                    patch.dict(os.environ, {"QUERY_ENGINE_MODEL_NAME": "original", "MEDIA_ENGINE_MODEL_NAME": "operator"}):
                self.assertEqual(config.get_settings().query_engine_model_name, "original")
                routes._write_env_updates({"QUERY_ENGINE_MODEL_NAME": "new-role-model"})
                self.assertEqual(config.get_settings().query_engine_model_name, "new-role-model")
                self.assertEqual(config.get_settings().media_engine_model_name, "operator")

    def test_mutations_check_session_and_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = create_engine("sqlite:///" + (Path(tmp) / "auth.db").as_posix(),
                                   connect_args={"check_same_thread": False})
            try:
                Base.metadata.create_all(engine)
                sessions = sessionmaker(bind=engine)
                app = FastAPI()
                app.include_router(routes.router)
                app.include_router(provider_routes.router)

                def temporary_session():
                    with sessions() as db:
                        yield db

                app.dependency_overrides[get_db] = temporary_session
                roles = {}
                with sessions.begin() as db:
                    for role in ["admin", "researcher"]:
                        token = secrets.token_hex(32)
                        user = AdminUser(username=role, role=role, password_hash="test-only")
                        db.add(user)
                        db.flush()
                        db.add(LoginSession(token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=user.id,
                                            expires_at=datetime.utcnow() + timedelta(hours=1)))
                        roles[role] = {"Authorization": "Bearer " + token}

                with TestClient(app) as client, patch.object(provider_routes, "resolve_api_key", return_value=("", "isolated")) as probe:
                    for path in ["/system/settings", "/provider/test"]:
                        with self.subTest(path=path):
                            payload = {"values": {}}
                            self.assertEqual(client.post(path, json=payload).status_code, 401)
                            self.assertEqual(client.post(path, json=payload, headers=roles["researcher"]).status_code, 403)
                            response = client.post(path, json=payload, headers=roles["admin"])
                            self.assertEqual(response.status_code, 200)
                            if path == "/system/settings":
                                self.assertEqual(response.json()["saved"], [])
                            else:
                                self.assertEqual(response.json()["status"], "config_required")
                    probe.assert_called_once()
            finally:
                engine.dispose()


if __name__ == "__main__":
    unittest.main()
