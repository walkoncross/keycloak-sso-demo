#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Keycloak(myrealm/myclient) 单点登录最小演示
- 启动: python3 sso_demo.py
- 访问: http://localhost:5000
流程: 首页 → 点登录 → 弹到 Keycloak 登录 → 回调换 token → 展示 token/用户信息 → 退出
"""

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
import urllib.request

import jwt
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, request, session, url_for
from jwt.algorithms import RSAAlgorithm

# ============ 配置:从 .env 加载(敏感信息不入库,见 .env.example) ============
load_dotenv()   # 读取同目录 .env;也可用环境变量覆盖

ISSUER        = os.getenv("ISSUER", "http://localhost:8080/realms/myrealm")
CLIENT_ID     = os.getenv("CLIENT_ID", "myclient")
CLIENT_SECRET = os.getenv("CLIENT_SECRET") or None   # public 客户端留空;confidential 填 secret
REDIRECT_URI  = os.getenv("REDIRECT_URI", "http://localhost:5001/callback")  # 必须和 Keycloak 配置一致
PORT          = int(os.getenv("PORT", "5001"))
# ======================================================================

app = Flask(__name__)
app.secret_key = secrets.token_hex(16)


def http_get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def http_post(url, data, headers=None):
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def get_well_known():
    """从发现文档拉取端点,避免把 URL 写死"""
    return http_get(f"{ISSUER}/.well-known/openid-configuration")


def decode_jwt_payload(token):
    """仅解码展示用,不验签;真实环境请用 JWKS 公钥验签(见 README)"""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.dumps(json.loads(base64.urlsafe_b64decode(payload)),
                          indent=2, ensure_ascii=False)
    except Exception:
        return "(解码失败)"


def pkce_challenge(verifier):
    """PKCE: code_challenge = BASE64URL(SHA256(code_verifier))"""
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("utf-8")


def verify_token(token, expected_aud):
    """
    用 JWKS 公钥验签 + 校验 iss/exp/aud。
    返回验证通过的 claims;失败抛 jwt.PyJWTError。
    仅支持非对称签名(RS256)。refresh_token 是 HS512 对称签名,
    Keycloak 不对外暴露对称 secret,无法本地验签,故不校验。
    """
    header = jwt.get_unverified_header(token)      # 取 kid,定位 JWKS 里对应的公钥
    w = get_well_known()
    keys = http_get(w["jwks_uri"])
    jwk = next(k for k in keys["keys"] if k.get("kid") == header.get("kid"))
    public_key = RSAAlgorithm.from_jwk(json.dumps(jwk))  # JWK -> RSA 公钥
    return jwt.decode(
        token, public_key,
        algorithms=["RS256"],
        issuer=ISSUER,       # 校验 iss
        audience=expected_aud,  # 校验 aud(access 是 account,id 是 myclient)
    )


def refresh_access_token(token):
    """用 refresh_token 换一组新 token(access 5 分钟过期后的静默续期)"""
    w = get_well_known()
    data = {
        "grant_type": "refresh_token",
        "refresh_token": token["refresh_token"],
        "client_id": CLIENT_ID,
    }
    if CLIENT_SECRET:
        data["client_secret"] = CLIENT_SECRET
    return http_post(w["token_endpoint"], data)


def get_valid_access_token():
    """返回会话里"肯定没过期"的 access_token;快过期则自动换新。续期失败返回 None。"""
    token = session.get("token")
    if not token:
        return None
    try:
        exp = jwt.decode(token["access_token"], options={"verify_signature": False}).get("exp", 0)
    except jwt.PyJWTError:
        return None
    if exp < time.time() + 30:  # 剩 <30s,静默续期
        try:
            session["token"] = refresh_access_token(token)
            token = session["token"]
        except Exception:
            return None  # refresh_token 也过期等情况,返回 None 让调用方引导重新登录
    return token.get("access_token")


@app.route("/")
def home():
    logged = "token" in session
    link = '<a href="/profile">查看我的信息</a> | <a href="/logout">退出</a>' \
        if logged else '<a href="/login">Login with Keycloak</a>'
    switch = '<a href="/login?force=1">切换用户(强制重新登录)</a>' if logged else \
             '<a href="/login?force=1">不登录演示:强制重新登录</a>'
    return f"""
    <html><body style="font-family: sans-serif; margin: 40px">
      <h3>Keycloak SSO 演示</h3>
      <p>realm: <code>myrealm</code> &nbsp;|&nbsp; client: <code>{CLIENT_ID}</code></p>
      <p>issuer: <code>{ISSUER}</code></p>
      <p>{link}</p>
      <p style="color:#666">{switch}(可选)</p>
    </body></html>"""


@app.route("/login")
def login():
    """构造授权 URL,302 弹去 Keycloak 登录页(public client + PKCE)"""
    w = get_well_known()
    state = secrets.token_urlsafe(16)
    code_verifier = secrets.token_urlsafe(64)   # 随机 verifier,回调时要用
    session["state"] = state
    session["code_verifier"] = code_verifier
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "openid profile email",
        "state": state,
        "code_challenge": pkce_challenge(code_verifier),  # PKCE 校验用
        "code_challenge_method": "S256",
    }
    if request.args.get("force") == "1":  # 强制重新认证(绕过已有 SSO 会话,弹出登录/选用户页)
        params["prompt"] = "login"
    return redirect(f"{w['authorization_endpoint']}?{urllib.parse.urlencode(params)}")


@app.route("/callback")
def callback():
    """Keycloak 回调:用 code 换 token(Authorization Code Flow)"""
    code = request.args.get("code")
    state = request.args.get("state")
    if not code or state != session.get("state"):
        return "state 校验失败,疑似 CSRF", 400
    w = get_well_known()
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
        "client_id": CLIENT_ID,
        "code_verifier": session.get("code_verifier", ""),  # PKCE 校验
    }
    if CLIENT_SECRET:  # 若改成 confidential 客户端,才需要带 secret
        data["client_secret"] = CLIENT_SECRET
    token = http_post(w["token_endpoint"], data)
    session["token"] = token
    return redirect("/profile")


@app.route("/profile")
def profile():
    if not session.get("token"):
        return redirect("/login")
    get_valid_access_token()   # 自动续期(若过期)
    token = session["token"]
    # 用 JWKS 公钥验签:access 的 aud 是 account,id 的 aud 是 CLIENT_ID
    try:
        v_at = verify_token(token["access_token"], expected_aud="account")
        v_id = verify_token(token["id_token"], expected_aud=CLIENT_ID)
        kid = jwt.get_unverified_header(token["id_token"]).get("kid")
        verified_html = f'<b style="color:green">验签通过 ✅ (id_token kid={kid})</b>'
        at_html = json.dumps(v_at, indent=2, ensure_ascii=False)
        id_html = json.dumps(v_id, indent=2, ensure_ascii=False)
    except jwt.PyJWTError as e:
        verified_html = f'<b style="color:red">验签失败 ❌ {e}</b>'
        at_html = decode_jwt_payload(token["access_token"])
        id_html = decode_jwt_payload(token["id_token"])
    return f"""
    <html><body style="font-family: monospace; margin: 40px; white-space: pre-wrap">
      <h3 style="font-family: sans-serif">登录成功</h3>
      <p style="font-family: sans-serif">{verified_html}</p>
      <p style="font-family: sans-serif">
        <a href="/userinfo">UserInfo</a> |
        <a href="/api-demo">调用受保护 API</a> |
        <a href="/refresh">手动刷新 token</a> |
        <a href="/logout">退出</a>
      </p>
      <b>access_token 验签后(claims):</b>
      {at_html}
      <hr><b>id_token 验签后(claims):</b>
      {id_html}
      <hr><b>refresh_token:</b> {token['refresh_token'][:40]}...
      <span style="color:#666">(HS512 对称签名,Keycloak 不暴露 secret,无法本地验签)</span>
    </body></html>"""


@app.route("/userinfo")
def userinfo():
    """用 access_token 调 UserInfo 端点拿用户资料"""
    token = session.get("token", {}).get("access_token")
    if not token:
        return redirect("/login")
    w = get_well_known()
    user = http_get(w["userinfo_endpoint"], {"Authorization": f"Bearer {token}"})
    return f"<pre style='margin:40px'>{json.dumps(user, indent=2, ensure_ascii=False)}</pre>"


@app.route("/logout")
def logout():
    """结束会话:清本地 session,并通知 Keycloak 端掉 SSO 会话"""
    token = session.get("token", {}).get("id_token")
    session.clear()
    w = get_well_known()
    params = {"post_logout_redirect_uri": url_for("home", _external=True)}
    if token:
        params["id_token_hint"] = token
    return redirect(f"{w['end_session_endpoint']}?{urllib.parse.urlencode(params)}")


@app.route("/api/me")
def api_me():
    """
    受保护业务接口(演示 API 鉴权):请求头带 Bearer token 才返回数据。
    用法: curl -H "Authorization: Bearer <access_token>" http://localhost:5001/api/me
    """
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else None
    if not token:  # 没有请求头,退回用会话里的 token(浏览器演示便利),自动续期
        token = get_valid_access_token()
    if not token:
        return jsonify({"error": "未携带 token"}), 401
    try:
        claims = verify_token(token, expected_aud="account")  # 验签 + iss/exp/aud
    except jwt.PyJWTError as e:
        return jsonify({"error": f"token 无效: {e}"}), 401
    return jsonify({
        "sub": claims["sub"],
        "username": claims.get("preferred_username"),
        "email": claims.get("email"),
        "roles": claims.get("realm_access", {}).get("roles", []),
    })


@app.route("/api-demo")
def api_demo():
    """浏览器里模拟"带 Bearer 请求受保护接口"的演示页"""
    token = get_valid_access_token()   # 过期自动续期,拿到的必是可用 token
    if not token:
        return "登录状态已失效,请 <a href='/login'>重新登录</a>", 401
    # 真实客户端行为:Authorization 头带 token 请求 /api/me
    req = urllib.request.Request(
        url_for("api_me", _external=True),
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return f"<pre style='margin:40px'>API 返回 {e.code}: {e.read().decode()}</pre>", e.code
    return f"<pre style='margin:40px'>{json.dumps(data, indent=2, ensure_ascii=False)}</pre>"


@app.route("/refresh")
def refresh():
    """手动触发 refresh_token 换新,演示续期"""
    token = session.get("token")
    if not token:
        return redirect("/login")
    try:
        new_token = refresh_access_token(token)
        session["token"] = new_token
        return f"""<pre style='margin:40px'>✅ 已换新 token
新的 access_token 验签通过? → <a href='/profile'>回 /profile 看</a>
iat: {jwt.decode(new_token['access_token'], options={{'verify_signature': False}})['iat']}
exp: {jwt.decode(new_token['access_token'], options={{'verify_signature': False}})['exp']}</pre>"""
    except urllib.error.HTTPError as e:
        return f"换新失败: {e.code} {e.reason}(可能 refresh_token 已过期,重新登录)", 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, debug=True)
