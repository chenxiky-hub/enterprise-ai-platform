-- ============================================================================
-- 企业 AI 平台 · 数据库结构（MySQL 8.0）
--
-- 本文件由 `make schema-sql` 自动生成，**请勿手工修改**。
-- 唯一事实来源：src/eap/db/models.py
-- 修改流程：改 models.py → make schema-sql → 提交本文件
-- 一致性校验：make check-sql（CI 用，过期则失败）
--
-- **命名规范**：所有业务表统一 `cx_eap_` 前缀，索引统一 `ix_cx_eap_` 前缀。
--   例：表 `cx_eap_users`、索引 `ix_cx_eap_runs_user_started`。
--   唯一例外是框架表 `alembic_version`（Alembic 自身约定，不参与改名）。
--
-- **表数口径**（避免"文档 20 / 实库 21"这类误会）：
--   本文件只列**业务表** 49 张。
--   实库里还会多一张框架表 `alembic_version`（Alembic 记录迁移版本用，不是业务模型），
--   所以 information_schema 里看到的是 49 + 1 = 50 张。
--   核对命令：python scripts/check_schema.py
--
-- 说明：
--   * 字符集统一 utf8mb4 / utf8mb4_0900_ai_ci（支持 emoji 与大小写不敏感比对）
--   * 时间字段统一存 UTC（连接级 SET time_zone='+00:00'）
--   * 所有 NOT NULL 列都带 DEFAULT，保证 DBA 手工插数不会因缺列报 1364
--   * TEXT 列使用表达式默认值 DEFAULT ('')（MySQL 不允许 TEXT 字面量默认值）
--   * 生产环境建表后应立即收回 audit_logs 的 UPDATE/DELETE 权限（append-only）
-- ============================================================================

SET NAMES utf8mb4;
SET time_zone = '+00:00';

CREATE DATABASE IF NOT EXISTS `eap`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE `eap`;

-- ---------------------------------------------------------------------------
-- cx_eap_agent_defs：Agent 定义：角色、提示词与工具白名单
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_agent_defs (
	name VARCHAR(64) NOT NULL COMMENT '标识，如 purchase_analyst', 
	display_name VARCHAR(96) NOT NULL COMMENT '展示名' DEFAULT '', 
	`role` VARCHAR(32) NOT NULL COMMENT '角色：planner / executor / reviewer' DEFAULT 'executor', 
	description VARCHAR(512) NOT NULL COMMENT '一句话说明这个 Agent 擅长什么（给 Planner 看）' DEFAULT '', 
	system_prompt TEXT NOT NULL COMMENT '系统提示词：职责边界与输出要求' DEFAULT (''), 
	allowed_tools TEXT NOT NULL COMMENT '可用工具白名单（JSON 数组）；空数组=不限制。运行时按它过滤，属硬约束' DEFAULT ('[]'), 
	max_rounds INTEGER NOT NULL COMMENT '单个 Agent 内部最多几轮工具循环' DEFAULT 2, 
	enabled BOOL NOT NULL COMMENT '停用后不参与编排' DEFAULT true, 
	sort_order INTEGER NOT NULL COMMENT '排序' DEFAULT 0, 
	published_version INTEGER NOT NULL COMMENT '当前生效的版本号；0=从未发布（编排时退回实时配置并标记未发布）' DEFAULT 0, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后修改时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (name)
) COMMENT='Agent 定义：角色、提示词与工具白名单';

-- ---------------------------------------------------------------------------
-- cx_eap_agent_versions：Agent 版本快照：回答'当时用的是哪一版提示词'
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_agent_versions (
	id VARCHAR(64) NOT NULL COMMENT '版本 ID（agv_ 前缀）', 
	agent_name VARCHAR(64) NOT NULL COMMENT '所属 Agent（cx_eap_agent_defs.name）', 
	version INTEGER NOT NULL COMMENT '版本号，从 1 递增', 
	snapshot JSON NOT NULL COMMENT '行为快照：提示词/工具白名单/轮数等', 
	content_hash VARCHAR(64) NOT NULL COMMENT '快照 sha256：内容相同则不新增版本' DEFAULT '', 
	note VARCHAR(300) NOT NULL COMMENT '变更说明' DEFAULT '', 
	status VARCHAR(16) NOT NULL COMMENT 'draft 草稿 / published 生效中 / archived 历史' DEFAULT 'draft', 
	created_by VARCHAR(64) NOT NULL DEFAULT '', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uk_agent_version UNIQUE (agent_name, version),
	KEY `ix_agent_version_name` (`agent_name`, `version`)
) COMMENT='Agent 版本快照：回答''当时用的是哪一版提示词''';

-- ---------------------------------------------------------------------------
-- cx_eap_alert_events：监控告警事件：open/ack/closed + 责任人 + 关联链路
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_alert_events (
	id VARCHAR(64) NOT NULL COMMENT '事件 ID（uuid hex）', 
	rule_id VARCHAR(64) NOT NULL COMMENT '触发规则（逻辑外键，不挂 FK）', 
	rule_name VARCHAR(96) NOT NULL COMMENT '规则名快照（规则删除后仍可读）', 
	metric VARCHAR(24) NOT NULL COMMENT '触发的指标', 
	threshold FLOAT NOT NULL COMMENT '阈值快照', 
	value FLOAT NOT NULL COMMENT '触发时实测值' DEFAULT 0, 
	sample_calls INTEGER NOT NULL COMMENT '窗口内调用数（评估样本量）' DEFAULT 0, 
	window_s INTEGER NOT NULL COMMENT '统计窗口（秒）' DEFAULT 300, 
	state VARCHAR(16) NOT NULL COMMENT '状态：open / ack / closed' DEFAULT 'open', 
	owner VARCHAR(64) NOT NULL COMMENT '责任人（确认人 users.id）' DEFAULT '', 
	trace_id VARCHAR(32) NOT NULL COMMENT '最近一条失败调用的链路 ID（点进链路排查）' DEFAULT '', 
	detail JSON NOT NULL COMMENT '现场快照：错误 Top、过滤条件、各分位延迟', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	ack_at DATETIME COMMENT '确认时间', 
	ack_by VARCHAR(64) COMMENT '确认人 users.id', 
	closed_at DATETIME COMMENT '关闭时间', 
	closed_by VARCHAR(64) COMMENT '关闭人 users.id', 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_alert_events_rule` (`rule_id`, `created_at`),
	KEY `ix_cx_eap_alert_events_state` (`state`, `created_at`)
) COMMENT='监控告警事件：open/ack/closed + 责任人 + 关联链路';

-- ---------------------------------------------------------------------------
-- cx_eap_alert_rules：监控告警规则：窗口指标阈值（对照 HLD 3.2 有状态告警）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_alert_rules (
	id VARCHAR(64) NOT NULL COMMENT '规则 ID（uuid hex）', 
	name VARCHAR(96) NOT NULL COMMENT '规则名（进告警文案）', 
	metric VARCHAR(24) NOT NULL COMMENT '指标：error_rate / p95_ms / calls_per_min / cost_per_call', 
	comparator VARCHAR(4) NOT NULL COMMENT '比较符：gte（暂只支持大于等于）' DEFAULT 'gte', 
	threshold FLOAT NOT NULL COMMENT '阈值', 
	window_s INTEGER NOT NULL COMMENT '统计窗口（秒）' DEFAULT 300, 
	min_calls INTEGER NOT NULL COMMENT '最小样本量：窗口内调用不足不评估（防误报）' DEFAULT 5, 
	filter_vendor VARCHAR(64) NOT NULL COMMENT '限厂商标识（空=不限）' DEFAULT '', 
	filter_model VARCHAR(96) NOT NULL COMMENT '限模型目录 id（空=不限）' DEFAULT '', 
	filter_agent VARCHAR(64) NOT NULL COMMENT '限 Agent 名（空=不限）' DEFAULT '', 
	filter_app VARCHAR(64) NOT NULL COMMENT '限来源应用 id（空=不限）' DEFAULT '', 
	enabled BOOL NOT NULL COMMENT '是否启用' DEFAULT true, 
	notify BOOL NOT NULL COMMENT '触发时是否钉钉推送' DEFAULT true, 
	created_by VARCHAR(64) NOT NULL COMMENT '创建人 users.id' DEFAULT '', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	updated_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_alert_rules_enabled` (`enabled`, `metric`)
) COMMENT='监控告警规则：窗口指标阈值（对照 HLD 3.2 有状态告警）';

-- ---------------------------------------------------------------------------
-- cx_eap_approvals：审批中心：申请/审批/意见全留痕，审批通过后落到 user_permissions
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_approvals (
	id VARCHAR(64) NOT NULL COMMENT '审批单 ID', 
	kind VARCHAR(32) NOT NULL COMMENT '类型：tool_grant（工具权限）/ perm_grant（权限点）/ other', 
	target VARCHAR(128) NOT NULL COMMENT '申请对象：工具名、权限码或自定义标识', 
	payload TEXT NOT NULL COMMENT '附加信息（JSON，如申请理由上下文）' DEFAULT (''), 
	reason VARCHAR(500) NOT NULL COMMENT '申请人填写的理由' DEFAULT (''), 
	status VARCHAR(16) NOT NULL COMMENT '状态：pending / approved / rejected / cancelled' DEFAULT 'pending', 
	requested_by VARCHAR(64) NOT NULL COMMENT '申请人 users.id', 
	requested_name VARCHAR(64) NOT NULL COMMENT '申请人显示名（冗余，防止用户改名后历史不可读）' DEFAULT (''), 
	decided_by VARCHAR(64) NOT NULL COMMENT '审批人 users.id' DEFAULT (''), 
	decided_name VARCHAR(64) NOT NULL COMMENT '审批人显示名' DEFAULT (''), 
	decided_at DATETIME COMMENT '审批时间', 
	decision_note VARCHAR(500) NOT NULL COMMENT '审批意见' DEFAULT (''), 
	trace_id VARCHAR(32) NOT NULL COMMENT '申请发生时的链路 ID' DEFAULT (''), 
	args_hash VARCHAR(64) NOT NULL COMMENT '写操作入参指纹（sha256），同参数重试复用同一张单' DEFAULT (''), 
	consumed_at DATETIME COMMENT '写操作实际执行时间（一单只能消费一次）', 
	consumed_trace VARCHAR(32) NOT NULL COMMENT '执行时的链路 ID' DEFAULT (''), 
	created_at DATETIME NOT NULL COMMENT '申请时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '更新时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_approvals_match` (`requested_by`, `kind`, `target`, `args_hash`),
	KEY `ix_cx_eap_approvals_requested_by` (`requested_by`),
	KEY `ix_cx_eap_approvals_status` (`status`, `created_at`),
	KEY `ix_cx_eap_approvals_target` (`kind`, `target`)
) COMMENT='审批中心：申请/审批/意见全留痕，审批通过后落到 user_permissions';

-- ---------------------------------------------------------------------------
-- cx_eap_audit_logs：审计日志（append-only）：登录/工具调用/授权拒绝/审批留痕
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_audit_logs (
	id BIGINT NOT NULL COMMENT '自增主键' AUTO_INCREMENT, 
	kind VARCHAR(48) NOT NULL COMMENT '事件类型：auth.login / auth.fail / tool.call / tool.denied / chat.turn', 
	actor VARCHAR(64) NOT NULL COMMENT '操作者 users.id（或用户名）', 
	subject VARCHAR(128) NOT NULL COMMENT '操作对象：工具名 / 会话 ID / login 等', 
	outcome VARCHAR(16) NOT NULL COMMENT '结果：ok / denied / error', 
	trace_id VARCHAR(32) NOT NULL COMMENT '链路追踪 ID' DEFAULT '', 
	run_id VARCHAR(64) NOT NULL COMMENT '关联执行 runs.id（可为空串）' DEFAULT '', 
	agent VARCHAR(64) NOT NULL COMMENT '产生该事件的组件名' DEFAULT '', 
	detail JSON NOT NULL COMMENT '事件详情（已脱敏，敏感字段以 *** 落库）', 
	ts DATETIME NOT NULL COMMENT '事件时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_audit_actor_ts` (`actor`, `ts`),
	KEY `ix_cx_eap_audit_kind_ts` (`kind`, `ts`),
	KEY `ix_cx_eap_audit_trace` (`trace_id`)
) COMMENT='审计日志（append-only）：登录/工具调用/授权拒绝/审批留痕';

-- ---------------------------------------------------------------------------
-- cx_eap_departments：钉钉部门树：按部门授角色、按部门做数据范围的依据
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_departments (
	dept_id VARCHAR(64) NOT NULL COMMENT '钉钉部门 ID', 
	parent_id VARCHAR(64) NOT NULL COMMENT '上级部门 ID；根部门为空' DEFAULT '', 
	name VARCHAR(128) NOT NULL COMMENT '部门名称' DEFAULT '', 
	path VARCHAR(512) NOT NULL COMMENT '路径，如 总部/IT/平台组' DEFAULT '', 
	order_no INTEGER NOT NULL COMMENT '钉钉侧排序号' DEFAULT 0, 
	member_count INTEGER NOT NULL COMMENT '直属成员数（同步时写入）' DEFAULT 0, 
	synced_at DATETIME NOT NULL COMMENT '最后同步时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (dept_id),
	KEY `ix_cx_eap_dept_parent` (`parent_id`)
) COMMENT='钉钉部门树：按部门授角色、按部门做数据范围的依据';

-- ---------------------------------------------------------------------------
-- cx_eap_dify_apps：Dify 应用目录：一个工作流对应平台一个工具
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_dify_apps (
	id VARCHAR(64) NOT NULL COMMENT '内部 ID（uuid hex）', 
	app_id VARCHAR(64) NOT NULL COMMENT 'Dify app_id', 
	name VARCHAR(128) NOT NULL COMMENT 'Dify 应用名', 
	mode VARCHAR(24) NOT NULL COMMENT '应用类型', 
	tool_name VARCHAR(64) NOT NULL COMMENT '平台工具名（dify.<slug>，模型看到的名字）', 
	api_key_enc TEXT NOT NULL COMMENT 'App Key（AES-GCM 密文，v1: 前缀）', 
	enabled BOOL NOT NULL COMMENT '是否对模型暴露', 
	input_schema JSON NOT NULL COMMENT '入参 schema（来自 Dify /parameters）', 
	last_sync_at DATETIME COMMENT '最近同步时间（UTC）', 
	sync_error VARCHAR(255) NOT NULL COMMENT '同步/取 schema 失败原因（空=正常）', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	UNIQUE (app_id), 
	UNIQUE (tool_name),
	KEY `ix_cx_eap_dify_apps_enabled` (`enabled`)
) COMMENT='Dify 应用目录：一个工作流对应平台一个工具';

-- ---------------------------------------------------------------------------
-- cx_eap_dingtalk_sync_logs：钉钉同步记录：可追溯每次同步的规模与失败原因
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_dingtalk_sync_logs (
	id VARCHAR(64) NOT NULL COMMENT '同步 ID（uuid hex）', 
	triggered_by VARCHAR(64) NOT NULL COMMENT '触发人 user_id；定时任务为 system' DEFAULT '', 
	status VARCHAR(16) NOT NULL COMMENT 'running / ok / failed' DEFAULT 'running', 
	depts_synced INTEGER NOT NULL COMMENT '同步部门数' DEFAULT 0, 
	users_created INTEGER NOT NULL COMMENT '新建用户数' DEFAULT 0, 
	users_updated INTEGER NOT NULL COMMENT '更新用户数' DEFAULT 0, 
	users_disabled INTEGER NOT NULL COMMENT '因离职/删除被停用的人数' DEFAULT 0, 
	error VARCHAR(512) NOT NULL COMMENT '失败原因（截断）' DEFAULT '', 
	started_at DATETIME NOT NULL COMMENT '开始时间（UTC）' DEFAULT (now()), 
	finished_at DATETIME COMMENT '结束时间（UTC）', 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_dt_sync_started` (`started_at`)
) COMMENT='钉钉同步记录：可追溯每次同步的规模与失败原因';

-- ---------------------------------------------------------------------------
-- cx_eap_eval_cases：评测用例（golden set）：L1 门禁冒烟 / L2 全量回归
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_eval_cases (
	id VARCHAR(64) NOT NULL COMMENT '用例 ID（ec_ + uuid hex）', 
	agent_name VARCHAR(64) NOT NULL COMMENT '目标 Agent（逻辑外键不挂 FK，与 AlertEvent.rule_id 同理）', 
	name VARCHAR(128) NOT NULL COMMENT '用例名（进报告与失败明细）', 
	level VARCHAR(4) NOT NULL COMMENT '级别：L1（门禁冒烟）/ L2（全量回归）' DEFAULT 'L2', 
	scorer VARCHAR(16) NOT NULL COMMENT '判分器：exact / contains / llm' DEFAULT 'contains', 
	input TEXT NOT NULL COMMENT '发给 Agent 的用户输入' DEFAULT (''), 
	expected TEXT NOT NULL COMMENT '期望：exact=期望全文；contains=每行一个关键词；llm=判定标准描述' DEFAULT (''), 
	enabled BOOL NOT NULL COMMENT '是否启用（停用不参与评测）' DEFAULT 1, 
	created_by VARCHAR(64) NOT NULL COMMENT '创建人 users.id' DEFAULT '', 
	created_at DATETIME NOT NULL COMMENT '创建时间' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '更新时间' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_eval_cases_agent` (`agent_name`, `level`, `enabled`)
) COMMENT='评测用例（golden set）：L1 门禁冒烟 / L2 全量回归';

-- ---------------------------------------------------------------------------
-- cx_eap_eval_runs：评测运行：一次批量评测的报告留档（门禁依据）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_eval_runs (
	id VARCHAR(64) NOT NULL COMMENT '运行 ID（er_ + uuid hex）', 
	agent_name VARCHAR(64) NOT NULL COMMENT '被评测的 Agent', 
	version INTEGER NOT NULL COMMENT '被评测的发布版本号（0=草稿/未发布）' DEFAULT 0, 
	`trigger` VARCHAR(16) NOT NULL COMMENT '触发方式：gate（发布门禁）/ manual' DEFAULT 'manual', 
	level VARCHAR(4) NOT NULL COMMENT '评测级别：L1 / L2' DEFAULT 'L2', 
	status VARCHAR(16) NOT NULL COMMENT '运行状态：completed / failed' DEFAULT 'completed', 
	total INTEGER NOT NULL COMMENT '用例总数' DEFAULT 0, 
	passed INTEGER NOT NULL COMMENT '通过数' DEFAULT 0, 
	failed INTEGER NOT NULL COMMENT '失败数' DEFAULT 0, 
	pass_rate FLOAT NOT NULL COMMENT '通过率（0~1）' DEFAULT 0, 
	duration_ms INTEGER NOT NULL COMMENT '总耗时（毫秒）' DEFAULT 0, 
	model_id VARCHAR(96) NOT NULL COMMENT '评测用的模型目录 id（复现评测结果用）' DEFAULT '', 
	detail JSON NOT NULL COMMENT '逐用例明细：case_id/name/scorer/passed/reason/actual/trace_id', 
	created_by VARCHAR(64) NOT NULL COMMENT '触发人 users.id（gate 为发布操作人）' DEFAULT '', 
	created_at DATETIME NOT NULL COMMENT '开始时间' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_eval_runs_agent` (`agent_name`, `created_at`)
) COMMENT='评测运行：一次批量评测的报告留档（门禁依据）';

-- ---------------------------------------------------------------------------
-- cx_eap_external_login_challenges：外部登录短期挑战
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_external_login_challenges (
	id VARCHAR(64) NOT NULL COMMENT '浏览器绑定凭据的 SHA-256 摘要', 
	state_hash VARCHAR(64) NOT NULL COMMENT 'OAuth state 的 SHA-256 摘要' DEFAULT '', 
	verifier VARCHAR(128) NOT NULL COMMENT 'PKCE verifier' DEFAULT '', 
	code VARCHAR(512) NOT NULL COMMENT '待一次性兑换的授权码' DEFAULT '', 
	expires_at DATETIME NOT NULL COMMENT '挑战有效期（UTC）', 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_external_login_challenges_expires_at` (`expires_at`)
) COMMENT='外部登录短期挑战';

-- ---------------------------------------------------------------------------
-- cx_eap_external_spans：外部 OTLP span：Dify 等工作流的节点级链路
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_external_spans (
	id BIGINT NOT NULL COMMENT '自增主键' AUTO_INCREMENT, 
	source VARCHAR(32) NOT NULL COMMENT '来源系统：dify', 
	trace_id VARCHAR(64) NOT NULL COMMENT 'OTel trace_id（32 位 hex）', 
	span_id VARCHAR(32) NOT NULL COMMENT 'OTel span_id（16 位 hex）', 
	parent_span_id VARCHAR(32) NOT NULL COMMENT '父 span_id（根为空）' DEFAULT '', 
	name VARCHAR(200) NOT NULL COMMENT 'span 名称（如 LLM / 知识检索）', 
	service VARCHAR(64) NOT NULL COMMENT 'service.name', 
	kind VARCHAR(24) NOT NULL COMMENT 'span kind：internal/client/server', 
	start_ns BIGINT NOT NULL COMMENT '开始时间（Unix 纳秒）', 
	end_ns BIGINT NOT NULL COMMENT '结束时间（Unix 纳秒）', 
	status VARCHAR(16) NOT NULL COMMENT '状态：ok / error / unset', 
	attributes JSON NOT NULL COMMENT 'OTel 属性原文', 
	created_at DATETIME NOT NULL COMMENT '入库时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_ext_span_start` (`start_ns`),
	KEY `ix_cx_eap_ext_span_trace` (`trace_id`)
) COMMENT='外部 OTLP span：Dify 等工作流的节点级链路';

-- ---------------------------------------------------------------------------
-- cx_eap_feedback：回答反馈：用于算采纳率与差评原因分布
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_feedback (
	id VARCHAR(64) NOT NULL COMMENT 'fb_ 前缀', 
	message_id BIGINT NOT NULL COMMENT '被评价的 assistant 消息 id', 
	session_id VARCHAR(64) NOT NULL DEFAULT '', 
	user_id VARCHAR(64) NOT NULL COMMENT '投票人', 
	rating SMALLINT NOT NULL COMMENT '1=有用 / -1=没用（不存 0：没投票就不该有行）', 
	reason VARCHAR(32) NOT NULL COMMENT '差评原因枚举，赞可空' DEFAULT '', 
	comment VARCHAR(500) NOT NULL COMMENT '补充说明（可选）' DEFAULT '', 
	trace_id VARCHAR(64) NOT NULL DEFAULT '', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	updated_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_feedback_message_user UNIQUE (message_id, user_id),
	KEY `ix_feedback_created` (`created_at`),
	KEY `ix_feedback_rating` (`rating`, `created_at`)
) COMMENT='回答反馈：用于算采纳率与差评原因分布';

-- ---------------------------------------------------------------------------
-- cx_eap_flow_runs：编排执行实例（含输入输出与计数）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_flow_runs (
	id VARCHAR(64) NOT NULL COMMENT 'fr_ 前缀', 
	flow_id VARCHAR(64) NOT NULL COMMENT 'cx_eap_flows.id', 
	flow_version INTEGER NOT NULL DEFAULT '0', 
	user_id VARCHAR(64) NOT NULL DEFAULT '', 
	status VARCHAR(16) NOT NULL COMMENT 'running / succeeded / failed / partial' DEFAULT 'running', 
	input JSON NOT NULL, 
	output JSON, 
	error VARCHAR(500) NOT NULL DEFAULT '', 
	trace_id VARCHAR(64) NOT NULL DEFAULT '', 
	node_count INTEGER NOT NULL DEFAULT '0', 
	ok_count INTEGER NOT NULL DEFAULT '0', 
	failed_count INTEGER NOT NULL DEFAULT '0', 
	skipped_count INTEGER NOT NULL DEFAULT '0', 
	mode VARCHAR(16) NOT NULL COMMENT 'run/rerun/node_test' DEFAULT 'run', 
	parent_run_id VARCHAR(64) NOT NULL COMMENT '重跑来源' DEFAULT '', 
	started_at DATETIME NOT NULL DEFAULT (now()), 
	finished_at DATETIME, 
	elapsed_ms INTEGER NOT NULL DEFAULT '0', 
	PRIMARY KEY (id),
	KEY `ix_flow_runs_flow` (`flow_id`, `started_at`)
) COMMENT='编排执行实例（含输入输出与计数）';

-- ---------------------------------------------------------------------------
-- cx_eap_flows：服务编排图：DAG 定义与发布版本
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_flows (
	id VARCHAR(64) NOT NULL COMMENT 'flow_ 前缀', 
	name VARCHAR(64) NOT NULL, 
	description VARCHAR(256) NOT NULL DEFAULT '', 
	spec JSON NOT NULL COMMENT '草稿图（可编辑）', 
	published_spec JSON COMMENT '已发布图（不可变快照）；None=从未发布', 
	version INTEGER NOT NULL COMMENT '已发布版本号，0=未发布' DEFAULT '0', 
	status VARCHAR(16) NOT NULL COMMENT 'draft / published' DEFAULT 'draft', 
	owner_user_id VARCHAR(64) NOT NULL DEFAULT '', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	updated_at DATETIME NOT NULL DEFAULT (now()), 
	published_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (name)
) COMMENT='服务编排图：DAG 定义与发布版本';

-- ---------------------------------------------------------------------------
-- cx_eap_kb_bases：知识库：文档集合 + 权限边界 + 切片参数
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_kb_bases (
	id VARCHAR(64) NOT NULL COMMENT '知识库 ID（kb_ 前缀）', 
	name VARCHAR(96) NOT NULL COMMENT '库名，全局唯一', 
	description VARCHAR(500) NOT NULL DEFAULT '', 
	data_domain VARCHAR(64) NOT NULL COMMENT '数据域（部门隔离用，空=全局）' DEFAULT '', 
	visibility VARCHAR(16) NOT NULL COMMENT '可见范围：org 全员 / private 仅创建者' DEFAULT 'org', 
	owner_user_id VARCHAR(64) NOT NULL DEFAULT '', 
	chunk_size INTEGER NOT NULL DEFAULT '700', 
	chunk_overlap INTEGER NOT NULL DEFAULT '100', 
	retrieval_mode VARCHAR(16) NOT NULL COMMENT '检索模式：fulltext=仅全文(零 token) / hybrid=全文+向量(存 MySQL) / vector=外部向量库' DEFAULT 'fulltext', 
	enabled BOOL NOT NULL DEFAULT true, 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT ck_kb_base_visibility CHECK (visibility IN ('org','private')), 
	UNIQUE (name)
) COMMENT='知识库：文档集合 + 权限边界 + 切片参数';

-- ---------------------------------------------------------------------------
-- cx_eap_kb_chunks：知识库切片：FULLTEXT(nGram) 中文检索 + 可选向量
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_kb_chunks (
	id VARCHAR(64) NOT NULL COMMENT '切片 ID（kbc_ 前缀）', 
	base_id VARCHAR(64) NOT NULL COMMENT '所属知识库（冗余，便于按库检索）', 
	doc_id VARCHAR(64) NOT NULL COMMENT '所属文档 kb_docs.id', 
	seq INTEGER NOT NULL COMMENT '文档内顺序' DEFAULT '0', 
	heading VARCHAR(200) NOT NULL COMMENT '所属标题（Markdown 标题路径）' DEFAULT '', 
	text TEXT NOT NULL COMMENT '切片正文', 
	chars INTEGER NOT NULL DEFAULT '0', 
	embedding JSON COMMENT '向量（可空：未配置 embedding 时只走全文检索）', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ft_kb_chunk_text` (`text`),
	KEY `ix_kb_chunk_base` (`base_id`),
	KEY `ix_kb_chunk_doc` (`doc_id`, `seq`)
) COMMENT='知识库切片：FULLTEXT(nGram) 中文检索 + 可选向量';

-- ---------------------------------------------------------------------------
-- cx_eap_kb_docs：知识库文档：原文 + 切片统计，同库内按内容哈希去重
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_kb_docs (
	id VARCHAR(64) NOT NULL COMMENT '文档 ID（kbd_ 前缀）', 
	base_id VARCHAR(64) NOT NULL COMMENT '所属知识库 kb_bases.id', 
	title VARCHAR(200) NOT NULL DEFAULT '', 
	source VARCHAR(16) NOT NULL COMMENT '来源：paste / upload / url' DEFAULT 'paste', 
	content TEXT NOT NULL COMMENT '原文全文（重新切片的依据）', 
	content_hash VARCHAR(64) NOT NULL COMMENT '内容 sha256：同库内去重' DEFAULT '', 
	chars INTEGER NOT NULL DEFAULT '0', 
	chunk_count INTEGER NOT NULL DEFAULT '0', 
	status VARCHAR(16) NOT NULL COMMENT 'indexed / failed' DEFAULT 'indexed', 
	error VARCHAR(500) NOT NULL DEFAULT '', 
	restricted_roles JSON NOT NULL COMMENT '文档级可见角色（空=继承知识库可见性）；填了则只对这些角色可见' DEFAULT ('[]'), 
	created_by VARCHAR(64) NOT NULL DEFAULT '', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uk_kb_doc_hash UNIQUE (base_id, content_hash),
	KEY `ix_kb_doc_base` (`base_id`, `created_at`)
) COMMENT='知识库文档：原文 + 切片统计，同库内按内容哈希去重';

-- ---------------------------------------------------------------------------
-- cx_eap_kb_queries：知识库检索日志：回答'大家在问什么、什么搜不到'
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_kb_queries (
	id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL DEFAULT '', 
	base_ids JSON NOT NULL COMMENT '本次检索涉及的库', 
	query VARCHAR(500) NOT NULL COMMENT '原始查询', 
	mode VARCHAR(16) NOT NULL COMMENT '本次实际走的检索模式' DEFAULT 'fulltext', 
	hits INTEGER NOT NULL COMMENT '命中条数' DEFAULT '0', 
	weak_hits INTEGER NOT NULL COMMENT '其中弱命中（分数低于阈值）条数' DEFAULT '0', 
	top_score FLOAT NOT NULL DEFAULT '0', 
	vec_used BOOL NOT NULL COMMENT '是否用到向量（区分零 token 与降级）' DEFAULT 0, 
	degraded VARCHAR(200) NOT NULL COMMENT '降级原因（向量库/embedding 不可用）' DEFAULT '', 
	latency_ms INTEGER NOT NULL DEFAULT '0', 
	trace_id VARCHAR(64) NOT NULL DEFAULT '', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_kb_query_created` (`created_at`),
	KEY `ix_kb_query_user` (`user_id`, `created_at`)
) COMMENT='知识库检索日志：回答''大家在问什么、什么搜不到''';

-- ---------------------------------------------------------------------------
-- cx_eap_llm_content：模型输入输出内容（截断脱敏，按保留期滚动删除）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_llm_content (
	id BIGINT NOT NULL COMMENT '自增主键' AUTO_INCREMENT, 
	trace_id VARCHAR(64) NOT NULL COMMENT '所属链路 trace_id', 
	user_id VARCHAR(64) NOT NULL COMMENT '发起人 users.id', 
	entry VARCHAR(32) NOT NULL COMMENT '入口：web_chat / openai_compat / anthropic', 
	model_id VARCHAR(64) NOT NULL COMMENT '模型别名', 
	`role` VARCHAR(16) NOT NULL COMMENT 'user / assistant / system', 
	content TEXT NOT NULL COMMENT '内容（已截断脱敏）', 
	chars INTEGER NOT NULL COMMENT '原始字符数', 
	truncated BOOL NOT NULL COMMENT '是否被截断（界面须显示，别让人误以为全文）', 
	redacted BOOL NOT NULL COMMENT '是否发生脱敏替换', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_llm_content_created` (`created_at`),
	KEY `ix_cx_eap_llm_content_trace` (`trace_id`)
) COMMENT='模型输入输出内容（截断脱敏，按保留期滚动删除）';

-- ---------------------------------------------------------------------------
-- cx_eap_llm_usage：模型调用计量流水：来源归因 + token 统计（成本与治理的数据基础）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_llm_usage (
	id BIGINT NOT NULL COMMENT '自增主键' AUTO_INCREMENT, 
	trace_id VARCHAR(32) NOT NULL COMMENT '链路 ID' DEFAULT '', 
	user_id VARCHAR(64) NOT NULL COMMENT '费用归属人 users.id' DEFAULT '', 
	source VARCHAR(32) NOT NULL COMMENT '来源：platform_chat 平台内对话 / external_api 下发 key 的外部调用 / system 内部任务' DEFAULT 'platform_chat', 
	entry VARCHAR(32) NOT NULL COMMENT '入口：web_chat / openai_compat / skill / cron' DEFAULT 'web_chat', 
	agent VARCHAR(64) NOT NULL COMMENT 'Agent 名称（历史数据为空）' DEFAULT '', 
	agent_version INTEGER NOT NULL COMMENT 'Agent 版本号（agent_versions.version_no；0=非 Agent 调用或未发布）' DEFAULT 0, 
	error_class VARCHAR(32) NOT NULL COMMENT '首因分类（HLD 3.5）：upstream_5xx/timeout/quota_exceeded 等，异常自动聚类用' DEFAULT '', 
	key_id VARCHAR(64) NOT NULL COMMENT '使用的虚拟 key（api_keys.id），平台内调用为空' DEFAULT '', 
	key_prefix VARCHAR(32) NOT NULL COMMENT 'key 前缀（便于展示与排查，泄露明文相关性低）' DEFAULT '', 
	app_id VARCHAR(64) NOT NULL COMMENT '来源应用 apps.id；空 = 平台内对话或未归因（故意不加外键：事实表不为归因字段阻塞写入）' DEFAULT '', 
	backfilled_at DATETIME COMMENT '成本补算时间；NULL = 原始结算值。补算只针对 price_id 为空的历史行', 
	client VARCHAR(32) NOT NULL COMMENT '客户端标识：cursor/cline/continue/python/unknown' DEFAULT '', 
	session_id VARCHAR(64) NOT NULL COMMENT '会话 ID（平台内）' DEFAULT '', 
	run_id VARCHAR(64) NOT NULL COMMENT '执行 ID' DEFAULT '', 
	model_id VARCHAR(96) NOT NULL COMMENT '模型目录 id' DEFAULT '', 
	vendor VARCHAR(64) NOT NULL COMMENT '厂商标识' DEFAULT '', 
	model_name VARCHAR(96) NOT NULL COMMENT '厂商真实模型名' DEFAULT '', 
	prompt_tokens INTEGER NOT NULL COMMENT '输入 token' DEFAULT 0, 
	completion_tokens INTEGER NOT NULL COMMENT '输出 token' DEFAULT 0, 
	total_tokens INTEGER NOT NULL COMMENT '合计 token' DEFAULT 0, 
	cached_tokens INTEGER NOT NULL COMMENT '输入中命中上游前缀缓存的部分（prompt_tokens 的子集）；历史行为 0，命中率按 0 计' DEFAULT 0, 
	cost FLOAT NOT NULL COMMENT '本次金额（元），按当时单价结算' DEFAULT 0, 
	price_id VARCHAR(64) NOT NULL COMMENT '结算所用价格行（空=未配价）' DEFAULT '', 
	estimated BOOL NOT NULL COMMENT 'token 是否为估算值（上游未返回 usage）' DEFAULT false, 
	latency_ms INTEGER NOT NULL COMMENT '端到端耗时（毫秒）' DEFAULT 0, 
	status VARCHAR(16) NOT NULL COMMENT '结果：ok / error' DEFAULT 'ok', 
	error_code VARCHAR(48) NOT NULL COMMENT '失败错误码' DEFAULT '', 
	created_at DATETIME NOT NULL COMMENT '发生时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_llm_usage_agent` (`agent`),
	KEY `ix_cx_eap_usage_created` (`created_at`),
	KEY `ix_cx_eap_usage_key_created` (`key_id`, `created_at`),
	KEY `ix_cx_eap_usage_model_created` (`model_id`, `created_at`),
	KEY `ix_cx_eap_usage_source_created` (`source`, `created_at`),
	KEY `ix_cx_eap_usage_user_created` (`user_id`, `created_at`)
) COMMENT='模型调用计量流水：来源归因 + token 统计（成本与治理的数据基础）';

-- ---------------------------------------------------------------------------
-- cx_eap_mcp_systems：（缺表注释）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_mcp_systems (
	name VARCHAR(64) NOT NULL, 
	display_name VARCHAR(96) NOT NULL, 
	environment VARCHAR(32) NOT NULL DEFAULT '', 
	owner VARCHAR(64) NOT NULL DEFAULT '', 
	enabled BOOL NOT NULL DEFAULT true, 
	PRIMARY KEY (name)
);

-- ---------------------------------------------------------------------------
-- cx_eap_model_prices：模型单价（按生效时间分段，历史账单不随改价变化）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_model_prices (
	id VARCHAR(64) NOT NULL COMMENT '价格 ID（mp_ 前缀）', 
	model_id VARCHAR(64) NOT NULL COMMENT '模型 ID（model_entries.id）', 
	vendor VARCHAR(64) NOT NULL DEFAULT '', 
	input_per_mtok FLOAT NOT NULL COMMENT '输入单价：元/百万 token' DEFAULT 0, 
	output_per_mtok FLOAT NOT NULL COMMENT '输出单价：元/百万 token' DEFAULT 0, 
	input_cache_per_mtok FLOAT NOT NULL COMMENT '缓存命中输入单价：元/百万 token；0 = 未配置（按输入单价结算，不猜测折扣）' DEFAULT 0, 
	currency VARCHAR(8) NOT NULL DEFAULT 'CNY', 
	effective_from DATETIME NOT NULL COMMENT '生效时间' DEFAULT (now()), 
	note VARCHAR(200) NOT NULL COMMENT '来源/备注' DEFAULT '', 
	created_by VARCHAR(64) NOT NULL DEFAULT '', 
	PRIMARY KEY (id), 
	CONSTRAINT uq_model_price_model_from UNIQUE (model_id, effective_from),
	KEY `ix_model_price_model` (`model_id`, `effective_from`)
) COMMENT='模型单价（按生效时间分段，历史账单不随改价变化）';

-- ---------------------------------------------------------------------------
-- cx_eap_model_vendors：模型厂商配置：端点 + 加密后的 API Key，可由界面管理
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_model_vendors (
	id VARCHAR(64) NOT NULL COMMENT '厂商 ID（mv_ 前缀）', 
	name VARCHAR(64) NOT NULL COMMENT '厂商标识，如 deepseek / qwen / zhipu（模型引用它）', 
	base_url VARCHAR(512) NOT NULL COMMENT 'OpenAI 兼容端点，如 https://api.deepseek.com/v1', 
	api_key_ct TEXT NOT NULL COMMENT 'API Key 密文（AES-GCM，含 nonce）' DEFAULT (''), 
	api_key_hint VARCHAR(32) NOT NULL COMMENT 'Key 末 4 位，仅供界面确认是哪把 key' DEFAULT '', 
	enabled BOOL NOT NULL COMMENT '停用后该厂商下模型不可选' DEFAULT true, 
	timeout_s INTEGER NOT NULL COMMENT '请求超时（秒）' DEFAULT 120, 
	extra_headers JSON NOT NULL COMMENT '附加请求头（如 OpenRouter 的 HTTP-Referer）', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后修改时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	UNIQUE (name),
	KEY `ix_cx_eap_model_vendors_enabled` (`enabled`)
) COMMENT='模型厂商配置：端点 + 加密后的 API Key，可由界面管理';

-- ---------------------------------------------------------------------------
-- cx_eap_permissions：权限码字典：域:对象:动作，支持 * 与 tool:* 通配
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_permissions (
	id VARCHAR(96) NOT NULL COMMENT '权限 ID，直接等于权限码', 
	code VARCHAR(96) NOT NULL COMMENT '权限码：域:对象:动作', 
	description VARCHAR(256) NOT NULL COMMENT '权限说明' DEFAULT '', 
	PRIMARY KEY (id), 
	UNIQUE (code)
) COMMENT='权限码字典：域:对象:动作，支持 * 与 tool:* 通配';

-- ---------------------------------------------------------------------------
-- cx_eap_quota_rules：用量配额规则：厂商级与个人级两级并存
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_quota_rules (
	id VARCHAR(64) NOT NULL COMMENT '规则 ID（uuid hex）', 
	scope VARCHAR(16) NOT NULL COMMENT '作用域：vendor（厂商）/ user（个人）', 
	scope_id VARCHAR(64) NOT NULL COMMENT '作用域对象：vendor_id 或 user_id', 
	period VARCHAR(8) NOT NULL COMMENT '周期：day / month（UTC 自然日/自然月）' DEFAULT 'day', 
	token_limit BIGINT NOT NULL COMMENT '本期 token 上限；0 表示不限制' DEFAULT 0, 
	cost_limit FLOAT NOT NULL COMMENT '本期金额上限（元）；0 表示不限制。部门预算用，只告警不拦截' DEFAULT 0, 
	alert_pcts TEXT NOT NULL COMMENT '告警阈值百分比（JSON 数组），达到后落一条告警，同一周期同一阈值只报一次' DEFAULT ('[80, 100]'), 
	enabled BOOL NOT NULL COMMENT '停用后该规则不生效' DEFAULT true, 
	note VARCHAR(255) NOT NULL COMMENT '备注：为什么设这个额度' DEFAULT '', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后修改时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_quota_scope UNIQUE (scope, scope_id, period)
) COMMENT='用量配额规则：厂商级与个人级两级并存';

-- ---------------------------------------------------------------------------
-- cx_eap_roles：角色：权限的集合载体
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_roles (
	id VARCHAR(64) NOT NULL COMMENT '角色 ID（r_ 前缀）', 
	code VARCHAR(64) NOT NULL COMMENT '角色编码，如 purchase_planner', 
	name VARCHAR(64) NOT NULL COMMENT '角色名称，如 采购计划员', 
	description VARCHAR(256) NOT NULL COMMENT '角色说明' DEFAULT '', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	UNIQUE (code)
) COMMENT='角色：权限的集合载体';

-- ---------------------------------------------------------------------------
-- cx_eap_runs：Agent 单次执行记录：审计与回放的最小单元
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_runs (
	id VARCHAR(64) NOT NULL COMMENT '执行 ID（uuid hex），对外暴露', 
	user_id VARCHAR(64) NOT NULL COMMENT '发起人 users.id', 
	session_id VARCHAR(64) NOT NULL COMMENT '所属会话 sessions.id' DEFAULT 'default', 
	agent_versions JSON NOT NULL COMMENT '本次各 Agent 使用的版本号：{agent_name: version}', 
	agent VARCHAR(64) NOT NULL COMMENT '承接的 Agent，如 purchase / inventory' DEFAULT '', 
	status VARCHAR(32) NOT NULL COMMENT '状态：running / waiting_approval / done / failed / cancelled' DEFAULT 'running', 
	trace_id VARCHAR(32) NOT NULL COMMENT '链路追踪 ID，与日志/OTel 对齐' DEFAULT '', 
	input_text TEXT NOT NULL COMMENT '用户原始输入' DEFAULT (''), 
	output_text TEXT NOT NULL COMMENT '最终回答（失败时为空）' DEFAULT (''), 
	error_code VARCHAR(48) COMMENT '失败时的错误码，见 eap.errors.ErrorCode', 
	started_at DATETIME NOT NULL COMMENT '开始时间（UTC）' DEFAULT (now()), 
	finished_at DATETIME COMMENT '结束时间（UTC）；未结束为 NULL', 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_runs_status` (`status`),
	KEY `ix_cx_eap_runs_trace` (`trace_id`),
	KEY `ix_cx_eap_runs_user_started` (`user_id`, `started_at`)
) COMMENT='Agent 单次执行记录：审计与回放的最小单元';

-- ---------------------------------------------------------------------------
-- cx_eap_runtime_config：运行时参数：界面可改，服务端 5 秒内热生效
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_runtime_config (
	`key` VARCHAR(64) NOT NULL COMMENT '配置组，如 resilience', 
	value JSON NOT NULL COMMENT '配置值（JSON）', 
	updated_by VARCHAR(64) NOT NULL DEFAULT '', 
	updated_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (`key`)
) COMMENT='运行时参数：界面可改，服务端 5 秒内热生效';

-- ---------------------------------------------------------------------------
-- cx_eap_sessions：对话会话：侧栏历史会话列表的来源
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_sessions (
	id VARCHAR(64) NOT NULL COMMENT '会话 ID（s_ 前缀 + uuid 片段）', 
	user_id VARCHAR(64) NOT NULL COMMENT '归属用户 users.id，越权访问返回 403', 
	title VARCHAR(128) NOT NULL COMMENT '会话标题，默认取首条用户消息前 32 字' DEFAULT '未命名会话', 
	model VARCHAR(64) NOT NULL COMMENT '默认模型别名 fast/default/strong' DEFAULT 'default', 
	message_count INTEGER NOT NULL COMMENT '消息条数（含用户与助手）' DEFAULT 0, 
	archived BOOL NOT NULL COMMENT '软删除标记：1=用户已删除，仅从列表隐藏，数据保留' DEFAULT false, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后活跃时间（UTC），列表按此倒序' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_sessions_archived` (`archived`),
	KEY `ix_cx_eap_sessions_user_updated` (`user_id`, `updated_at`)
) COMMENT='对话会话：侧栏历史会话列表的来源';

-- ---------------------------------------------------------------------------
-- cx_eap_skills：技能：提示词 + 建议工具的任务模板，供用户一键带入对话
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_skills (
	id VARCHAR(64) NOT NULL COMMENT '技能标识（sk_ 前缀或语义 id），如 order_status', 
	name VARCHAR(96) NOT NULL COMMENT '展示名，如 查订单状态' DEFAULT '', 
	description VARCHAR(512) NOT NULL COMMENT '一句话说明这个技能做什么' DEFAULT '', 
	category VARCHAR(32) NOT NULL COMMENT '分类：采购/仓储/财务…（技能广场按它分组）' DEFAULT '', 
	prompt TEXT NOT NULL COMMENT '带进对话的提示词模板，可用 {{变量}} 占位' DEFAULT (''), 
	tools JSON NOT NULL COMMENT '该技能建议使用的工具（MCP 工具全名），仅作展示与提示', 
	enabled BOOL NOT NULL COMMENT '停用后不在技能广场展示' DEFAULT true, 
	sort_order INTEGER NOT NULL COMMENT '排序，越小越靠前' DEFAULT 0, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后修改时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id),
	KEY `ix_cx_eap_skills_category` (`category`, `sort_order`)
) COMMENT='技能：提示词 + 建议工具的任务模板，供用户一键带入对话';

-- ---------------------------------------------------------------------------
-- cx_eap_users：权限主体：钉钉员工与外部用户单表区分（CHECK 约束保证类型与字段匹配）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_users (
	id VARCHAR(64) NOT NULL COMMENT '用户 ID（u_ 前缀 + 唯一标识）', 
	user_type VARCHAR(24) NOT NULL COMMENT '用户类型：dingtalk_employee(钉钉员工) / external(外部用户)' DEFAULT 'dingtalk_employee', 
	username VARCHAR(64) NOT NULL COMMENT '登录账号，全局唯一', 
	display_name VARCHAR(64) NOT NULL COMMENT '显示名（界面展示用）' DEFAULT '', 
	password_hash VARCHAR(256) NOT NULL COMMENT '口令哈希，scrypt 格式；钉钉免登用户为空串' DEFAULT '', 
	dingtalk_user_id VARCHAR(64) COMMENT '钉钉 userid，员工必填且唯一；外部用户为 NULL', 
	department VARCHAR(128) NOT NULL COMMENT '所属部门（钉钉组织架构同步）' DEFAULT '', 
	company_name VARCHAR(128) NOT NULL COMMENT '所属公司，外部用户必填' DEFAULT '', 
	contact_person VARCHAR(64) NOT NULL COMMENT '联系人姓名（外部用户）' DEFAULT '', 
	mobile VARCHAR(32) NOT NULL COMMENT '手机号' DEFAULT '', 
	email VARCHAR(128) NOT NULL COMMENT '邮箱' DEFAULT '', 
	data_scope VARCHAR(256) NOT NULL COMMENT '数据范围，形如 warehouse=NB;org=SC；空串=无数据权限' DEFAULT '', 
	status VARCHAR(16) NOT NULL COMMENT '账号状态：active / disabled（disabled 登录直接拒绝）' DEFAULT 'active', 
	is_superuser BOOL NOT NULL COMMENT '超级管理员，绕过权限码校验' DEFAULT false, 
	token_version INTEGER NOT NULL COMMENT '令牌版本号：改密/禁用后自增，使已签发的 access token 立即失效' DEFAULT 1, 
	must_change_password BOOL NOT NULL COMMENT '是否必须改密：管理员设初始口令后置 true，改密成功置 false' DEFAULT false, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	last_login_at DATETIME COMMENT '最后登录时间（UTC）', 
	PRIMARY KEY (id), 
	CONSTRAINT ck_users_type_fields CHECK ((user_type = 'dingtalk_employee' AND dingtalk_user_id IS NOT NULL) OR (user_type = 'external' AND company_name <> '') OR (user_type = 'local')), 
	UNIQUE (username), 
	UNIQUE (dingtalk_user_id),
	KEY `ix_cx_eap_users_mobile` (`mobile`),
	KEY `ix_cx_eap_users_type_status` (`user_type`, `status`)
) COMMENT='权限主体：钉钉员工与外部用户单表区分（CHECK 约束保证类型与字段匹配）';

-- ---------------------------------------------------------------------------
-- cx_eap_apps：应用注册表：密钥、配额、计费都按 app 归因
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_apps (
	id VARCHAR(64) NOT NULL COMMENT 'app_ 前缀', 
	code VARCHAR(64) NOT NULL COMMENT '应用编码（对外口径，如 purchase-system）', 
	name VARCHAR(64) NOT NULL COMMENT '中文名', 
	description VARCHAR(256) NOT NULL COMMENT '用途说明' DEFAULT '', 
	owner_user_id VARCHAR(64) NOT NULL COMMENT '负责人 users.id（配额与账单的对接人）', 
	department VARCHAR(64) NOT NULL COMMENT '归属部门（成本分摊口径）' DEFAULT '', 
	status VARCHAR(16) NOT NULL COMMENT 'active / disabled' DEFAULT 'active', 
	created_at DATETIME NOT NULL DEFAULT (now()), 
	updated_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id), 
	UNIQUE (code), 
	FOREIGN KEY(owner_user_id) REFERENCES cx_eap_users (id),
	KEY `ix_cx_eap_apps_owner` (`owner_user_id`, `status`)
) COMMENT='应用注册表：密钥、配额、计费都按 app 归因';

-- ---------------------------------------------------------------------------
-- cx_eap_dept_role_mappings：部门到角色的映射：通讯录同步时自动授角色
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_dept_role_mappings (
	id VARCHAR(64) NOT NULL COMMENT '映射 ID（uuid hex）', 
	dept_id VARCHAR(64) NOT NULL COMMENT '钉钉部门 ID（映射的起点）', 
	role_id VARCHAR(64) NOT NULL COMMENT '要授予的角色', 
	include_children BOOL NOT NULL COMMENT '是否对子部门同样生效' DEFAULT true, 
	enabled BOOL NOT NULL COMMENT '停用后不再参与授予' DEFAULT true, 
	note VARCHAR(255) NOT NULL COMMENT '备注' DEFAULT '', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_dept_role UNIQUE (dept_id, role_id), 
	FOREIGN KEY(role_id) REFERENCES cx_eap_roles (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_dept_role_role` (`role_id`)
) COMMENT='部门到角色的映射：通讯录同步时自动授角色';

-- ---------------------------------------------------------------------------
-- cx_eap_external_identities：外部企业身份绑定
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_external_identities (
	id VARCHAR(64) NOT NULL COMMENT '身份绑定键的 SHA-256 摘要', 
	provider VARCHAR(16) NOT NULL COMMENT '身份来源' DEFAULT '', 
	app_id VARCHAR(64) NOT NULL COMMENT '身份应用 ID' DEFAULT '', 
	tenant_key VARCHAR(64) NOT NULL COMMENT '企业租户 ID' DEFAULT '', 
	subject VARCHAR(128) NOT NULL COMMENT '应用内用户标识' DEFAULT '', 
	user_id VARCHAR(64) NOT NULL COMMENT '平台用户 ID', 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES cx_eap_users (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_external_identities_directory` (`provider`, `app_id`, `tenant_key`)
) COMMENT='外部企业身份绑定';

-- ---------------------------------------------------------------------------
-- cx_eap_flow_steps：编排节点执行记录：每个节点一行
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_flow_steps (
	id VARCHAR(64) NOT NULL, 
	run_id VARCHAR(64) NOT NULL, 
	node_id VARCHAR(64) NOT NULL, 
	node_type VARCHAR(24) NOT NULL DEFAULT '', 
	layer INTEGER NOT NULL DEFAULT '0', 
	seq INTEGER NOT NULL DEFAULT '0', 
	status VARCHAR(16) NOT NULL COMMENT 'ok / failed / skipped' DEFAULT 'ok', 
	input JSON NOT NULL, 
	output JSON, 
	error VARCHAR(500) NOT NULL DEFAULT '', 
	elapsed_ms INTEGER NOT NULL DEFAULT '0', 
	started_at DATETIME NOT NULL DEFAULT (now()), 
	PRIMARY KEY (id), 
	FOREIGN KEY(run_id) REFERENCES cx_eap_flow_runs (id) ON DELETE CASCADE,
	KEY `ix_flow_steps_run` (`run_id`, `seq`)
) COMMENT='编排节点执行记录：每个节点一行';

-- ---------------------------------------------------------------------------
-- cx_eap_mcp_servers：MCP 服务清单：广场的展示元数据（连通性由配置上游决定）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_mcp_servers (
	system_name VARCHAR(64), 
	published_tools JSON, 
	endpoint_url VARCHAR(255), 
	rest_tool JSON, 
	name VARCHAR(64) NOT NULL COMMENT '上游标识，与 EAP_MCP__UPSTREAMS 的键一致，如 ifs', 
	display_name VARCHAR(96) NOT NULL COMMENT '展示名，如 IFS 采购系统' DEFAULT '', 
	description VARCHAR(512) NOT NULL COMMENT '一句话说明这个服务能做什么' DEFAULT '', 
	category VARCHAR(32) NOT NULL COMMENT '分类：采购/仓储/财务/物流…（广场按它分组）' DEFAULT '', 
	owner VARCHAR(64) NOT NULL COMMENT '负责人（出问题找谁）' DEFAULT '', 
	docs_url VARCHAR(512) NOT NULL COMMENT '文档/使用说明链接' DEFAULT '', 
	base_url VARCHAR(255) NOT NULL COMMENT 'MCP 服务地址，如 http://10.0.0.8:8080；留空表示地址仍由 EAP_MCP__UPSTREAMS 提供' DEFAULT '', 
	transport VARCHAR(16) NOT NULL COMMENT '传输方式：http（stdio/sse 预留）' DEFAULT 'http', 
	auth_type VARCHAR(16) NOT NULL COMMENT '下游鉴权：passthrough 透传调用方令牌 / bearer / header 自定义头 / none' DEFAULT 'passthrough', 
	auth_header_name VARCHAR(64) NOT NULL COMMENT 'auth_type=header 时的头名' DEFAULT 'Authorization', 
	auth_secret_ct VARCHAR(512) NOT NULL COMMENT '下游凭据密文（AES-256-GCM，v1: 前缀）。绝不明文入库、绝不出现在响应里' DEFAULT '', 
	auth_secret_hint VARCHAR(32) NOT NULL COMMENT '凭据提示（末 4 位），用于确认是哪一把' DEFAULT '', 
	health_status VARCHAR(16) NOT NULL COMMENT '健康状态：unknown / online / offline' DEFAULT 'unknown', 
	server_version VARCHAR(32) NOT NULL COMMENT '上游 initialize 返回的版本号' DEFAULT '', 
	last_checked_at DATETIME COMMENT '最后一次健康探测时间（UTC）', 
	enabled BOOL NOT NULL COMMENT '停用后不在广场展示、路由不命中' DEFAULT true, 
	sort_order INTEGER NOT NULL COMMENT '排序，越小越靠前' DEFAULT 0, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后修改时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (name), 
	CONSTRAINT fk_cx_eap_mcp_servers_system_name_cx_eap_mcp_systems FOREIGN KEY(system_name) REFERENCES cx_eap_mcp_systems (name),
	KEY `ix_cx_eap_mcp_servers_category` (`category`, `sort_order`),
	KEY `ix_cx_eap_mcp_servers_system_name` (`system_name`)
) COMMENT='MCP 服务清单：广场的展示元数据（连通性由配置上游决定）';

-- ---------------------------------------------------------------------------
-- cx_eap_messages：会话消息原文：前端回显与模型上下文拼接
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_messages (
	id BIGINT NOT NULL COMMENT '自增主键，同时决定消息顺序' AUTO_INCREMENT, 
	run_id VARCHAR(64) COMMENT '关联执行 runs.id；对话消息可为空', 
	session_id VARCHAR(64) COMMENT '所属会话 sessions.id，按会话直查', 
	`role` VARCHAR(16) NOT NULL COMMENT '角色：user / assistant / system', 
	content TEXT NOT NULL COMMENT '消息正文（Markdown 原文）' DEFAULT (''), 
	name VARCHAR(64) COMMENT '产生该消息的 provider 或工具名，便于溯源', 
	trace_id VARCHAR(32) NOT NULL COMMENT '产生该条消息的调用链路' DEFAULT (''), 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	FOREIGN KEY(run_id) REFERENCES cx_eap_runs (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_messages_run` (`run_id`, `id`),
	KEY `ix_cx_eap_messages_session` (`session_id`, `id`)
) COMMENT='会话消息原文：前端回显与模型上下文拼接';

-- ---------------------------------------------------------------------------
-- cx_eap_model_entries：模型目录：前端选择器里的一行，引用所属厂商
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_model_entries (
	id VARCHAR(96) NOT NULL COMMENT '模型标识（前端传值，全局唯一），如 deepseek-chat', 
	vendor_id VARCHAR(64) NOT NULL COMMENT '所属厂商 model_vendors.id', 
	model_name VARCHAR(96) NOT NULL COMMENT '发给厂商的真实模型名，如 deepseek-reasoner', 
	label VARCHAR(96) NOT NULL COMMENT '界面展示名，空则用 id' DEFAULT '', 
	aliases JSON NOT NULL COMMENT '兼容别名，如 ["fast","default"]；别名必须全局唯一', 
	reasoning BOOL NOT NULL COMMENT '是否输出思考内容（前端展示思考块）' DEFAULT false, 
	enabled BOOL NOT NULL COMMENT '停用后不在选择器出现' DEFAULT true, 
	sort_order INTEGER NOT NULL COMMENT '排序，越小越靠前' DEFAULT 0, 
	price_in_per_m FLOAT NOT NULL COMMENT '输入价（元 / 百万 token），0 表示未配置' DEFAULT 0, 
	price_out_per_m FLOAT NOT NULL COMMENT '输出价（元 / 百万 token），0 表示未配置' DEFAULT 0, 
	published BOOL NOT NULL COMMENT '是否发布到订阅广场（员工可申请）。false 则仅管理员可见' DEFAULT true, 
	is_default BOOL NOT NULL COMMENT '是否默认选中项；全表最多一条为 true（由接口保证）' DEFAULT false, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后修改时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	FOREIGN KEY(vendor_id) REFERENCES cx_eap_model_vendors (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_model_entries_enabled` (`enabled`),
	KEY `ix_cx_eap_model_entries_vendor` (`vendor_id`, `sort_order`)
) COMMENT='模型目录：前端选择器里的一行，引用所属厂商';

-- ---------------------------------------------------------------------------
-- cx_eap_quota_alerts：配额告警记录：同一周期同一阈值只报一次，可人工确认
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_quota_alerts (
	id VARCHAR(64) NOT NULL COMMENT '告警 ID（uuid hex）', 
	rule_id VARCHAR(64) NOT NULL COMMENT '触发规则', 
	scope VARCHAR(16) NOT NULL COMMENT '冗余：作用域，便于列表直接展示', 
	scope_id VARCHAR(64) NOT NULL COMMENT '冗余：作用域对象', 
	period_key VARCHAR(16) NOT NULL COMMENT '周期标识，如 2026-10-24（日）或 2026-10（月）', 
	threshold_pct INTEGER NOT NULL COMMENT '触发的阈值百分比' DEFAULT 0, 
	used_tokens BIGINT NOT NULL COMMENT '触发时的已用量' DEFAULT 0, 
	limit_tokens BIGINT NOT NULL COMMENT '触发时的上限快照' DEFAULT 0, 
	used_cost FLOAT NOT NULL COMMENT '触发时已用金额（元）；金额类告警用' DEFAULT 0, 
	limit_cost FLOAT NOT NULL COMMENT '触发时金额上限快照（元）' DEFAULT 0, 
	level VARCHAR(16) NOT NULL COMMENT '级别：warn（预警）/ block（已拦截）' DEFAULT 'warn', 
	acknowledged_at DATETIME COMMENT '确认时间；未确认为 NULL', 
	acknowledged_by VARCHAR(64) COMMENT '确认人 users.id', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_quota_alert_once UNIQUE (rule_id, period_key, threshold_pct), 
	FOREIGN KEY(rule_id) REFERENCES cx_eap_quota_rules (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_quota_alert_created` (`created_at`)
) COMMENT='配额告警记录：同一周期同一阈值只报一次，可人工确认';

-- ---------------------------------------------------------------------------
-- cx_eap_refresh_tokens：刷新令牌白名单：只存哈希，登出/改密即撤销
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_refresh_tokens (
	id VARCHAR(64) NOT NULL COMMENT '令牌记录 ID', 
	user_id VARCHAR(64) NOT NULL COMMENT '归属用户 users.id', 
	token_hash VARCHAR(128) NOT NULL COMMENT '刷新令牌的 sha256 哈希（不存明文）', 
	expires_at DATETIME NOT NULL COMMENT '过期时间（UTC）', 
	revoked_at DATETIME COMMENT '撤销时间（UTC）；NULL 表示仍有效', 
	created_at DATETIME NOT NULL COMMENT '签发时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES cx_eap_users (id) ON DELETE CASCADE, 
	UNIQUE (token_hash),
	KEY `ix_cx_eap_refresh_user` (`user_id`)
) COMMENT='刷新令牌白名单：只存哈希，登出/改密即撤销';

-- ---------------------------------------------------------------------------
-- cx_eap_role_permissions：角色-权限关联：外键保证权限码不会拼错
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_role_permissions (
	role_id VARCHAR(64) NOT NULL COMMENT '角色 roles.id', 
	permission_code VARCHAR(96) NOT NULL COMMENT '权限码 permissions.code', 
	PRIMARY KEY (role_id, permission_code), 
	FOREIGN KEY(role_id) REFERENCES cx_eap_roles (id) ON DELETE CASCADE, 
	FOREIGN KEY(permission_code) REFERENCES cx_eap_permissions (code) ON DELETE CASCADE
) COMMENT='角色-权限关联：外键保证权限码不会拼错';

-- ---------------------------------------------------------------------------
-- cx_eap_run_steps：多 Agent 执行的步骤流水：用于回放与成本归因
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_run_steps (
	id VARCHAR(64) NOT NULL COMMENT '步骤 ID（uuid hex）', 
	run_id VARCHAR(64) NOT NULL COMMENT '所属执行 runs.id', 
	seq INTEGER NOT NULL COMMENT '序号，从 1 开始' DEFAULT 0, 
	agent VARCHAR(64) NOT NULL COMMENT '执行的 Agent' DEFAULT '', 
	kind VARCHAR(24) NOT NULL COMMENT '类型：plan / delegate / tool / review / answer' DEFAULT 'step', 
	title VARCHAR(255) NOT NULL COMMENT '这一行给用户看的标题' DEFAULT '', 
	rationale VARCHAR(300) NOT NULL COMMENT '一步一句话理由：为什么调这个工具 / 为什么这么分工（模型当轮自述，未自述则为空）' DEFAULT '', 
	tool_name VARCHAR(128) NOT NULL COMMENT '调用的工具名（kind=tool 时）' DEFAULT '', 
	args_json TEXT NOT NULL COMMENT '工具入参（JSON）' DEFAULT ('{}'), 
	result_json TEXT NOT NULL COMMENT '工具结果（JSON，截断保存）' DEFAULT ('{}'), 
	status VARCHAR(16) NOT NULL COMMENT '状态：ok / error / skipped' DEFAULT 'ok', 
	error VARCHAR(255) NOT NULL COMMENT '失败原因' DEFAULT '', 
	tokens INTEGER NOT NULL COMMENT '本步消耗 token' DEFAULT 0, 
	latency_ms INTEGER NOT NULL COMMENT '本步耗时' DEFAULT 0, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	FOREIGN KEY(run_id) REFERENCES cx_eap_runs (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_run_steps_run_seq` (`run_id`, `seq`)
) COMMENT='多 Agent 执行的步骤流水：用于回放与成本归因';

-- ---------------------------------------------------------------------------
-- cx_eap_user_departments：用户-部门关联：一个人可属多部门
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_user_departments (
	id INTEGER NOT NULL COMMENT '自增主键' AUTO_INCREMENT, 
	user_id VARCHAR(64) NOT NULL COMMENT '平台用户 ID', 
	dept_id VARCHAR(64) NOT NULL COMMENT '钉钉部门 ID', 
	is_primary BOOL NOT NULL COMMENT '是否主部门' DEFAULT false, 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_user_dept UNIQUE (user_id, dept_id), 
	FOREIGN KEY(user_id) REFERENCES cx_eap_users (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_user_dept` (`dept_id`)
) COMMENT='用户-部门关联：一个人可属多部门';

-- ---------------------------------------------------------------------------
-- cx_eap_user_permissions：用户级直授权限：审批通过后写入，与角色权限合并生效
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_user_permissions (
	id BIGINT NOT NULL COMMENT '自增主键' AUTO_INCREMENT, 
	user_id VARCHAR(64) NOT NULL COMMENT '被授权用户', 
	permission_code VARCHAR(96) NOT NULL COMMENT '权限码，如 tool:ifs.pickup_query:call', 
	granted_by VARCHAR(64) NOT NULL COMMENT '授予人（审批人）' DEFAULT (''), 
	approval_id VARCHAR(64) NOT NULL COMMENT '来源审批单，便于追溯' DEFAULT (''), 
	reason VARCHAR(500) NOT NULL COMMENT '授予理由（抄自审批单）' DEFAULT (''), 
	expires_at DATETIME COMMENT '过期时间，空=长期', 
	created_at DATETIME NOT NULL COMMENT '授予时间' DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_cx_eap_user_permissions UNIQUE (user_id, permission_code), 
	FOREIGN KEY(user_id) REFERENCES cx_eap_users (id),
	KEY `ix_cx_eap_user_permissions_user_id` (`user_id`)
) COMMENT='用户级直授权限：审批通过后写入，与角色权限合并生效';

-- ---------------------------------------------------------------------------
-- cx_eap_user_roles：用户-角色关联：一个用户可多角色，权限取并集
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_user_roles (
	user_id VARCHAR(64) NOT NULL COMMENT '用户 users.id', 
	role_id VARCHAR(64) NOT NULL COMMENT '角色 roles.id', 
	source VARCHAR(16) NOT NULL COMMENT '来源：manual（手工授予）/ dingtalk（部门映射或默认角色自动授予）' DEFAULT 'manual', 
	granted_at DATETIME NOT NULL COMMENT '授予时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (user_id, role_id), 
	FOREIGN KEY(user_id) REFERENCES cx_eap_users (id) ON DELETE CASCADE, 
	FOREIGN KEY(role_id) REFERENCES cx_eap_roles (id) ON DELETE CASCADE
) COMMENT='用户-角色关联：一个用户可多角色，权限取并集';

-- ---------------------------------------------------------------------------
-- cx_eap_api_keys：虚拟 API Key：员工本地工具使用，哈希存储、可吊销、按订阅限范围
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_api_keys (
	id VARCHAR(64) NOT NULL COMMENT 'key ID（uuid hex），对外暴露', 
	user_id VARCHAR(64) NOT NULL COMMENT '归属人 users.id', 
	name VARCHAR(64) NOT NULL COMMENT '备注名，如 我的笔记本-Cursor' DEFAULT '', 
	prefix VARCHAR(32) NOT NULL COMMENT '前缀（sk-eap-xxxxxxxx），用于识别与展示，唯一', 
	key_hash VARCHAR(64) NOT NULL COMMENT '明文密钥的 sha256（hex）。**库里绝不留明文**', 
	app_id VARCHAR(64) COMMENT '归属应用 apps.id；NULL = 个人工具 key（未归因到具体应用）', 
	allowed_models JSON NOT NULL COMMENT '允许的模型 id 列表；空数组=按归属人的订阅范围', 
	status VARCHAR(16) NOT NULL COMMENT '状态：active 可用 / revoked 已吊销' DEFAULT 'active', 
	expires_at DATETIME COMMENT '过期时间（UTC，NULL 表示长期有效）', 
	last_used_at DATETIME COMMENT '最后使用时间（UTC），用于识别僵尸 key', 
	created_at DATETIME NOT NULL COMMENT '创建时间（UTC）' DEFAULT (now()), 
	revoked_at DATETIME COMMENT '吊销时间（UTC）', 
	revoked_by VARCHAR(64) NOT NULL COMMENT '吊销操作人 users.id' DEFAULT '', 
	PRIMARY KEY (id), 
	CONSTRAINT uq_api_keys_prefix UNIQUE (prefix), 
	FOREIGN KEY(user_id) REFERENCES cx_eap_users (id), 
	FOREIGN KEY(app_id) REFERENCES cx_eap_apps (id),
	KEY `ix_cx_eap_api_keys_user` (`user_id`, `status`)
) COMMENT='虚拟 API Key：员工本地工具使用，哈希存储、可吊销、按订阅限范围';

-- ---------------------------------------------------------------------------
-- cx_eap_model_subscriptions：模型订阅：员工对模型使用权的申请与审批记录
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cx_eap_model_subscriptions (
	id VARCHAR(64) NOT NULL COMMENT '订阅 ID（uuid hex），对外暴露', 
	user_id VARCHAR(64) NOT NULL COMMENT '申请人 users.id', 
	model_id VARCHAR(96) NOT NULL COMMENT '申请的模型 model_entries.id', 
	status VARCHAR(16) NOT NULL COMMENT '状态：pending 待审批 / active 已开通 / rejected 已驳回 / revoked 已取消' DEFAULT 'pending', 
	note VARCHAR(255) NOT NULL COMMENT '申请理由（员工填写，便于审批判断）' DEFAULT '', 
	decided_by VARCHAR(64) NOT NULL COMMENT '审批人 users.id（未审为空）' DEFAULT '', 
	decided_at DATETIME COMMENT '审批时间（UTC，未审为 NULL）', 
	created_at DATETIME NOT NULL COMMENT '申请时间（UTC）' DEFAULT (now()), 
	updated_at DATETIME NOT NULL COMMENT '最后变更时间（UTC）' DEFAULT (now()), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_sub_user_model UNIQUE (user_id, model_id), 
	FOREIGN KEY(user_id) REFERENCES cx_eap_users (id), 
	FOREIGN KEY(model_id) REFERENCES cx_eap_model_entries (id) ON DELETE CASCADE,
	KEY `ix_cx_eap_sub_status` (`status`, `created_at`),
	KEY `ix_cx_eap_sub_user` (`user_id`, `status`)
) COMMENT='模型订阅：员工对模型使用权的申请与审批记录';


-- ============================================================================
-- 索引一览（按表）
-- ============================================================================
--   cx_eap_agent_versions KEY        ix_agent_version_name              (`agent_name`, `version`)
--   cx_eap_agent_versions UNIQUE KEY uk_agent_version                   (`agent_name`, `version`)
--   cx_eap_alert_events KEY        ix_cx_eap_alert_events_rule        (`rule_id`, `created_at`)
--   cx_eap_alert_events KEY        ix_cx_eap_alert_events_state       (`state`, `created_at`)
--   cx_eap_alert_rules KEY        ix_cx_eap_alert_rules_enabled      (`enabled`, `metric`)
--   cx_eap_approvals   KEY        ix_cx_eap_approvals_match          (`requested_by`, `kind`, `target`, `args_hash`)
--   cx_eap_approvals   KEY        ix_cx_eap_approvals_requested_by   (`requested_by`)
--   cx_eap_approvals   KEY        ix_cx_eap_approvals_status         (`status`, `created_at`)
--   cx_eap_approvals   KEY        ix_cx_eap_approvals_target         (`kind`, `target`)
--   cx_eap_audit_logs  KEY        ix_cx_eap_audit_actor_ts           (`actor`, `ts`)
--   cx_eap_audit_logs  KEY        ix_cx_eap_audit_kind_ts            (`kind`, `ts`)
--   cx_eap_audit_logs  KEY        ix_cx_eap_audit_trace              (`trace_id`)
--   cx_eap_departments KEY        ix_cx_eap_dept_parent              (`parent_id`)
--   cx_eap_dify_apps   KEY        ix_cx_eap_dify_apps_enabled        (`enabled`)
--   cx_eap_dingtalk_sync_logs KEY        ix_cx_eap_dt_sync_started          (`started_at`)
--   cx_eap_eval_cases  KEY        ix_cx_eap_eval_cases_agent         (`agent_name`, `level`, `enabled`)
--   cx_eap_eval_runs   KEY        ix_cx_eap_eval_runs_agent          (`agent_name`, `created_at`)
--   cx_eap_external_login_challenges KEY        ix_cx_eap_external_login_challenges_expires_at (`expires_at`)
--   cx_eap_external_spans KEY        ix_cx_eap_ext_span_start           (`start_ns`)
--   cx_eap_external_spans KEY        ix_cx_eap_ext_span_trace           (`trace_id`)
--   cx_eap_feedback    KEY        ix_feedback_created                (`created_at`)
--   cx_eap_feedback    KEY        ix_feedback_rating                 (`rating`, `created_at`)
--   cx_eap_feedback    UNIQUE KEY uq_feedback_message_user           (`message_id`, `user_id`)
--   cx_eap_flow_runs   KEY        ix_flow_runs_flow                  (`flow_id`, `started_at`)
--   cx_eap_kb_chunks   KEY        ft_kb_chunk_text                   (`text`)
--   cx_eap_kb_chunks   KEY        ix_kb_chunk_base                   (`base_id`)
--   cx_eap_kb_chunks   KEY        ix_kb_chunk_doc                    (`doc_id`, `seq`)
--   cx_eap_kb_docs     KEY        ix_kb_doc_base                     (`base_id`, `created_at`)
--   cx_eap_kb_docs     UNIQUE KEY uk_kb_doc_hash                     (`base_id`, `content_hash`)
--   cx_eap_kb_queries  KEY        ix_kb_query_created                (`created_at`)
--   cx_eap_kb_queries  KEY        ix_kb_query_user                   (`user_id`, `created_at`)
--   cx_eap_llm_content KEY        ix_cx_eap_llm_content_created      (`created_at`)
--   cx_eap_llm_content KEY        ix_cx_eap_llm_content_trace        (`trace_id`)
--   cx_eap_llm_usage   KEY        ix_cx_eap_llm_usage_agent          (`agent`)
--   cx_eap_llm_usage   KEY        ix_cx_eap_usage_created            (`created_at`)
--   cx_eap_llm_usage   KEY        ix_cx_eap_usage_key_created        (`key_id`, `created_at`)
--   cx_eap_llm_usage   KEY        ix_cx_eap_usage_model_created      (`model_id`, `created_at`)
--   cx_eap_llm_usage   KEY        ix_cx_eap_usage_source_created     (`source`, `created_at`)
--   cx_eap_llm_usage   KEY        ix_cx_eap_usage_user_created       (`user_id`, `created_at`)
--   cx_eap_model_prices KEY        ix_model_price_model               (`model_id`, `effective_from`)
--   cx_eap_model_prices UNIQUE KEY uq_model_price_model_from          (`model_id`, `effective_from`)
--   cx_eap_model_vendors KEY        ix_cx_eap_model_vendors_enabled    (`enabled`)
--   cx_eap_quota_rules UNIQUE KEY uq_quota_scope                     (`scope`, `scope_id`, `period`)
--   cx_eap_runs        KEY        ix_cx_eap_runs_status              (`status`)
--   cx_eap_runs        KEY        ix_cx_eap_runs_trace               (`trace_id`)
--   cx_eap_runs        KEY        ix_cx_eap_runs_user_started        (`user_id`, `started_at`)
--   cx_eap_sessions    KEY        ix_cx_eap_sessions_archived        (`archived`)
--   cx_eap_sessions    KEY        ix_cx_eap_sessions_user_updated    (`user_id`, `updated_at`)
--   cx_eap_skills      KEY        ix_cx_eap_skills_category          (`category`, `sort_order`)
--   cx_eap_users       KEY        ix_cx_eap_users_mobile             (`mobile`)
--   cx_eap_users       KEY        ix_cx_eap_users_type_status        (`user_type`, `status`)
--   cx_eap_apps        KEY        ix_cx_eap_apps_owner               (`owner_user_id`, `status`)
--   cx_eap_dept_role_mappings KEY        ix_cx_eap_dept_role_role           (`role_id`)
--   cx_eap_dept_role_mappings UNIQUE KEY uq_dept_role                       (`dept_id`, `role_id`)
--   cx_eap_external_identities KEY        ix_cx_eap_external_identities_directory (`provider`, `app_id`, `tenant_key`)
--   cx_eap_flow_steps  KEY        ix_flow_steps_run                  (`run_id`, `seq`)
--   cx_eap_mcp_servers KEY        ix_cx_eap_mcp_servers_category     (`category`, `sort_order`)
--   cx_eap_mcp_servers KEY        ix_cx_eap_mcp_servers_system_name  (`system_name`)
--   cx_eap_messages    KEY        ix_cx_eap_messages_run             (`run_id`, `id`)
--   cx_eap_messages    KEY        ix_cx_eap_messages_session         (`session_id`, `id`)
--   cx_eap_model_entries KEY        ix_cx_eap_model_entries_enabled    (`enabled`)
--   cx_eap_model_entries KEY        ix_cx_eap_model_entries_vendor     (`vendor_id`, `sort_order`)
--   cx_eap_quota_alerts KEY        ix_cx_eap_quota_alert_created      (`created_at`)
--   cx_eap_quota_alerts UNIQUE KEY uq_quota_alert_once                (`rule_id`, `period_key`, `threshold_pct`)
--   cx_eap_refresh_tokens KEY        ix_cx_eap_refresh_user             (`user_id`)
--   cx_eap_run_steps   KEY        ix_cx_eap_run_steps_run_seq        (`run_id`, `seq`)
--   cx_eap_user_departments KEY        ix_cx_eap_user_dept                (`dept_id`)
--   cx_eap_user_departments UNIQUE KEY uq_user_dept                       (`user_id`, `dept_id`)
--   cx_eap_user_permissions KEY        ix_cx_eap_user_permissions_user_id (`user_id`)
--   cx_eap_user_permissions UNIQUE KEY uq_cx_eap_user_permissions         (`user_id`, `permission_code`)
--   cx_eap_api_keys    KEY        ix_cx_eap_api_keys_user            (`user_id`, `status`)
--   cx_eap_api_keys    UNIQUE KEY uq_api_keys_prefix                 (`prefix`)
--   cx_eap_model_subscriptions KEY        ix_cx_eap_sub_status               (`status`, `created_at`)
--   cx_eap_model_subscriptions KEY        ix_cx_eap_sub_user                 (`user_id`, `status`)
--   cx_eap_model_subscriptions UNIQUE KEY uq_sub_user_model                  (`user_id`, `model_id`)

-- 共 49 张业务表

-- ============================================================================
-- 附录：框架表（不由 models.py 生成，不在上面的业务表之内）
-- ============================================================================
--
-- alembic_version —— 迁移版本记账表
--   * 谁建的：Alembic 自己（建表语句里没有 comment 参数，所以原样为空，
--     由迁移 6aa5a53fd4f9 补上注释）
--   * 干什么：记录已应用的迁移版本，每行一个版本号；最新一条 = 当前 head
--   * 查看：`alembic current`
--   * 不要手工删改：删掉后 upgrade 会从头重放，创建已存在的表会失败
--
CREATE TABLE IF NOT EXISTS `alembic_version` (
  `version_num` varchar(32) NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='Alembic 迁移版本记账表（框架表，非业务）：每行一个已应用的迁移版本号，最新版本 = 当前 head';

-- 业务表 49 张 + 框架表 1 张 = 实库共 50 张
