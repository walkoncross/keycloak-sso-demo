# Keycloak SSO 演示:完整测试流程(myrealm / myclient)

本机跑通 Keycloak 单点登录的完整记录:从容器搭建 → realm/client/user 配置 → 演示应用 → 全流程测试 → token 解读。

## 1. 环境总览

| 组件 | 版本/说明 | 地址 |
|---|---|---|
| Keycloak | 26.7.2(`start-dev` 模式,容器 `angry_allen`) | `http://localhost:8080` |
| 管理台 | 登录用永久管理员账号(初始 `KEYCLOAK_ADMIN=admin` 引导的是**临时**管理员,已删除并另建了正式管理员) | `http://localhost:8080/admin` |
| realm | `myrealm` | — |
| client | `myclient`,**public 类型**(无 secret,用 PKCE) | — |
| 用户 | `myuser`(已设密码) | — |
| 演示应用 | Python 3.12 + Flask,`sso_demo.py` | `http://localhost:5001` |

## 2. 环境搭建

### 2.1 Keycloak 容器

```bash
# 注意:宿主机端口映射必须带上 -p,否则容器内起了也访问不到
docker rm -f angry_allen
docker run -d --name angry_allen \
  -p 8080:8080 \
  -e KEYCLOAK_ADMIN=admin \
  -e KEYCLOAK_ADMIN_PASSWORD=admin \
  quay.io/keycloak/keycloak:26.7.2 start-dev
```

- 启动约 30 秒,`docker logs -f angry_allen` 看到 `started in ... Listening on: http://0.0.0.0:8080` 即就绪。
- 用环境变量引导的 admin 属于**临时管理员**,管理台会提示"create a permanent admin account and delete the temporary one"。处理方式:Users 里建一个永久管理员(设非临时密码、Role mappings 里 Assign role 并选 **Filter by realm roles** 才能看到 `admin` 角色),然后删掉临时账号。
- 密钥存在容器内 H2(`/opt/keycloak/data/h2`),**容器重建会重新生成全套密钥(kid 全变)**,生产要挂数据卷。

**或者用 docker-compose(推荐,数据卷持久化)**:

```bash
cd keycloak-sso-demo
docker compose up -d      # 数据存在 keycloak_data 卷里,容器重建配置/密钥不丢
docker compose down       # 停止(数据保留)
docker compose down -v    # 停止并清空数据卷(重新初始化)
```

> 注意:`docker compose up` 会占用 8080,如果之前手动 `docker run` 的 `angry_allen` 还在跑,先 `docker stop angry_allen` 再起 compose。

### 2.2 Keycloak 管理台配置

1. 登录 `http://localhost:8080/admin` → 右上角 `Create realm` 建 **myrealm**
2. **Clients → Create client**:
   - Client type: OpenID Connect
   - Client ID: `myclient`
   - **Client authentication: 关**(关闭 = public,没有 Credentials 标签;开启 = confidential 会有 secret)
   - **Valid redirect URIs** 添加:`http://localhost:5001/callback`
3. **Users → Create user** 建 **myuser**,设置 `first name/last name/email`,再进该用户 **Credentials → Set password** 设密码

## 3. 演示应用

```
keycloak-sso-demo/
├── sso_demo.py       # Flask 应用:Authorization Code Flow + PKCE + JWKS 验签
├── .env              # 配置(真实值,已被 .gitignore 排除,不入库)
├── .env.example      # 配置模板(复制为 .env 填写)
├── .gitignore
├── docker-compose.yml
└── README.md
```

依赖(本机已装):`flask`、`PyJWT>=2.8`、`cryptography`(RS256 验签需要)、`python-dotenv`。

**配置全部从 `.env` 读取**(`python-dotenv` 加载),`sso_demo.py` 代码里无硬编码配置,可用环境变量覆盖。`.env` 内容:

```ini
ISSUER=http://localhost:8080/realms/myrealm
CLIENT_ID=myclient
CLIENT_SECRET=            # public 留空;confidential 填 secret
REDIRECT_URI=http://localhost:5001/callback
PORT=5001
```

> 为什么是 5001 不是 5000:macOS 的 AirPlay Receiver(ControlCenter)默认占着 5000。

## 4. 完整测试流程(已实测通过)

### 步骤 1:启动演示服务

```bash
cd keycloak-sso-demo
python3 sso_demo.py        # 或后台: nohup python3 sso_demo.py > /tmp/sso_demo.log 2>&1 &
```

验证首页:`curl -s -o /dev/null -w "%{http_code}" http://localhost:5001/` → `200`

### 步骤 2:验证授权跳转被 Keycloak 接受(可选,无头检查)

```bash
LOC=$(curl -s -D - -o /dev/null http://localhost:5001/login | grep -i '^Location:' | tr -d '\r' | awk '{print $2}')
curl -s --max-time 8 "$LOC" | grep -oE "Sign in to your account|Invalid redirect" 
# 期望输出:Sign in to your account(而不是 Invalid redirect)
```

授权 URL 长这样(注意已带 `code_challenge` 和 `code_challenge_method=S256`):

```
http://localhost:8080/realms/myrealm/protocol/openid-connect/auth
  ?client_id=myclient
  &redirect_uri=http%3A%2F%2Flocalhost%3A5001%2Fcallback
  &response_type=code&scope=openid+profile+email&state=...
  &code_challenge=...&code_challenge_method=S256
```

### 步骤 3:浏览器完整登录

打开 `http://localhost:5001` → 点 **Login with Keycloak** → 弹到 Keycloak 登录页 → 用 **myuser** 登录 → 自动跳回 `http://localhost:5001/callback`(应用用 code + code_verifier 换 token)→ 展示 `/profile`。

### 步骤 4:查看结果

- **`/profile`** — 用 **JWKS 公钥验签** access_token(aud=`account`)和 id_token(aud=`myclient`),通过则显示"验签通过 ✅"并展示验证后的 claims;**若 access_token 剩 <30s 过期,会自动用 refresh_token 静默续期**
- **`/api/me`** — **受保护业务接口**:请求头带 `Authorization: Bearer <token>` 才返回数据,否则 401(演示真实 API 鉴权)
- **`/api-demo`** — 浏览器里模拟"带 Bearer 请求受保护接口"的演示页
- **`/refresh`** — 手动触发 refresh_token 换新,看 iat/exp 刷新
- **`/userinfo`** — 用 access_token 调 UserInfo 端点返回的真实用户资料
- **`/logout`** — 带 id_token_hint 跳 Keycloak 端掉 SSO 会话

> 验签逻辑:`GET /realms/myrealm/protocol/openid-connect/certs` 拿 JWKS → 按 token header 的 `kid` 找到对应公钥 → `RSAAlgorithm.from_jwk()` 构造公钥 → `jwt.decode(...)` 校验签名 + `iss` + `exp` + `aud`。myrealm 的 JWKS 里有 2 个 RSA 密钥(`RS256` 签名 / `RSA-OAEP` 加密)。

**用 curl 验证 API 鉴权**(模拟真实客户端):

```bash
# 无 token → 401
curl -s http://localhost:5001/api/me
# 带有效 access_token → 200 返回用户信息(把 TOKEN 换成 /profile 里验签后的 access_token)
curl -s -H "Authorization: Bearer <access_token>" http://localhost:5001/api/me
# 带伪造 token → 401
curl -s -H "Authorization: Bearer fake.token.here" http://localhost:5001/api/me
```

## 5. 测试结果解读(token 里藏的信息)

实测登录后返回三样东西:

| Token | typ | 关键点 |
|---|---|---|
| access_token | `Bearer` | 访问 API 用;**默认 5 分钟过期**(`exp - iat = 300s`);`aud` 默认是 `account` 而非 `myclient` |
| id_token | `ID` | 证明身份用;`aud = myclient`;含 `at_hash`(access_token 摘要) |
| refresh_token | HS512 签名 | 过期后换新 access_token,不用重新登录 |

实测 access_token payload 要点:

```json
{
  "iss": "http://localhost:8080/realms/myrealm",
  "aud": "account",                 // 注意:不是 myclient
  "sub": "6a77ddf3-118b-4b2c-a615-9b4431ec57a4",   // myuser 全局唯一 ID
  "azp": "myclient",                // 授权方
  "sid": "YtuWTW2r1DjnYRaCwHDZKuf2",  // 会话 ID,退出时用它端会话
  "preferred_username": "myuser",
  "email": "zhaoyafei0210@gmail.com",
  "email_verified": false,
  "realm_access": { "roles": ["default-roles-myrealm", "offline_access", "uma_authorization"] }
}
```

三个容易被忽略的点:

1. **`aud` 陷阱**:access_token 的 `aud` 默认是 `account`,只有 id_token 的 `aud` 是 `myclient`。业务 API 鉴权别拿 `aud` 判断归属;验签时两者要分别用各自的 `aud`。
2. **每个 realm 一套密钥**:refresh_token 的 header `kid`(`dad8742...`)是 **myrealm 自己的** HS512 密钥,和 master realm 那套(如 `cde1d579...`)是两套独立密钥。JWT 验签时要按 realm 取对应的 JWKS。
3. **令牌生命周期**:5 分钟后 access_token 过期 → 用 refresh_token 走 `/token` 端点换新,实现"登录一次,持续可用"。

> **验签 vs 解密**:access/id token 是 RS256 **非对称**签名,可用 JWKS **公钥**验签(refresh_token 是 HS512 **对称**签名,Keycloak 不暴露对称 secret,**无法本地验签**)。验签不等于解密——token 内容任何人都能解码看,验签只保证"确实是 Keycloak 发的、没被篡改"。

## 6. 关键点与坑

- **`redirect_uri` 必须与 Keycloak 配置逐字符一致**(含端口),否则报 `invalid_redirect_uri`
- **public 客户端必须用 PKCE**:靠 `code_verifier` 证明回调者就是发起登录者,防授权码被截获;`code_challenge = BASE64URL(SHA256(verifier))`
- **验证 ≠ 解码**:`/profile` 已用 JWKS 公钥验签(校验签名/iss/exp/aud)。生产环境同样必须验签,不能只解码信任 payload
- **refresh_token 验不了签**:HS512 对称签名,密钥只在 Keycloak 里,客户端拿不到;要校验就交给 Keycloak 的 introspection 端点
- **临时管理员**:环境变量引导的 admin 会被标记临时,建议尽快换正式管理员并删除
- **容器重建丢密钥**:Keycloak 密钥存容器内 H2,`docker rm` 重建会全部重新生成;生产必须挂数据卷持久化 `/opt/keycloak/data`

## 7. 常见报错对照

| 现象 | 原因 | 解法 |
|---|---|---|
| 登录页报 `invalid_redirect_uri` | 回调地址与配置不一致 | 核对 `http://localhost:5001/callback` |
| 回调报 `invalid_grant` / `Invalid code_verifier` | PKCE 参数没对上 | 刷新页面重新登录 |
| `docker ps` PORTS 只有 `8080/tcp` 没有 `->` | 没加 `-p 8080:8080` | 重建容器加端口映射 |
| 宿主机访问 `localhost:8080` 连接被拒 | 容器没启动/未映射 | `docker ps` + `docker logs` 排查 |
| 登录提示 `Invalid username or password` 且日志 `user_not_found` | 该用户不存在 | 换正确的用户(myuser)登录 |
