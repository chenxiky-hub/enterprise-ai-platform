import type { RestToolDefinition } from "../../api/types";

type JsonObject = Record<string, unknown>;
type Parameter = RestToolDefinition["parameters"][number];

export interface OpenApiOperation {
  path: string;
  label: string;
  operationId: string;
  description: string;
  server: string;
  parameters: Parameter[];
  responsePaths: string[];
  unavailable?: string;
}

export const MAX_OPENAPI_BYTES = 2 * 1024 * 1024;
const parameterName = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;

function object(value: unknown): JsonObject {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : {};
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function array(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function resolve(document: JsonObject, value: unknown, visited = new Set<string>()): JsonObject {
  const item = object(value);
  if (!Object.hasOwn(item, "$ref")) return item;
  const ref = text(item.$ref);
  if (!ref.startsWith("#/") || visited.has(ref) || visited.size >= 20) {
    throw new Error("仅支持文档内可解析的引用");
  }
  visited.add(ref);
  let target: unknown = document;
  for (const part of decodeURIComponent(ref.slice(2)).split("/")) {
    const key = part.replace(/~1/g, "/").replace(/~0/g, "~");
    if (!Object.hasOwn(object(target), key)) throw new Error("文档内引用不存在");
    target = object(target)[key];
  }
  return resolve(document, target, visited);
}

function readParameters(document: JsonObject, common: unknown, operation: unknown): Parameter[] {
  const merged = new Map<string, JsonObject>();
  for (const entry of [...array(common), ...array(operation)]) {
    const parameter = resolve(document, entry);
    merged.set(`${text(parameter.in)}:${text(parameter.name)}`, parameter);
  }
  const parameters: Parameter[] = [];
  for (const parameter of merged.values()) {
    const name = text(parameter.name);
    if (parameter.in !== "query") {
      if (parameter.required === true || ["path", "body", "formData"].includes(text(parameter.in))) {
        throw new Error(`暂不支持必需的 ${text(parameter.in)} 参数：${name}`);
      }
      continue;
    }
    const schema = resolve(document, parameter.schema ?? parameter);
    const type = schema.type;
    if (!parameterName.test(name) || !["string", "integer", "number", "boolean"].some((item) => item === type)) {
      throw new Error(`暂不支持查询参数：${name}`);
    }
    if (parameters.length >= 16) throw new Error("查询参数超过 16 个");
    parameters.push({
      name,
      query_name: "",
      type: type as Parameter["type"],
      required: parameter.required === true,
      description: text(parameter.description ?? schema.description).slice(0, 160),
    });
  }
  return parameters;
}

function responsePaths(document: JsonObject, responses: unknown, swagger: boolean): string[] {
  const definitions = object(responses);
  const status = Object.keys(definitions).find((code) => /^2(?:\d{2}|XX)$/.test(code));
  if (!status) return [];
  try {
    const response = resolve(document, definitions[status]);
    const content = object(response.content);
    const mediaType = Object.keys(content).find((type) => type === "application/json" || type.endsWith("+json"));
    const fields: string[] = [];
    function visit(schema: unknown, parts: string[]) {
      if (parts.length >= 5) return;
      for (const [key, child] of Object.entries(object(resolve(document, schema).properties))) {
        if (!/^[A-Za-z0-9_-]+$/.test(key) || fields.length >= 60) continue;
        const next = [...parts, key];
        const path = next.join(".");
        if (path.length > 255) continue;
        fields.push(path);
        visit(child, next);
      }
    }
    visit(swagger ? response.schema : mediaType ? object(content[mediaType]).schema : undefined, []);
    return fields;
  } catch {
    return [];
  }
}

function serverOf(document: JsonObject, path: JsonObject, get: JsonObject, swagger: boolean): string {
  if (swagger) {
    const host = text(document.host);
    const scheme = (array(get.schemes).length ? array(get.schemes) : array(document.schemes))
      .map(text).find((value) => value === "https" || value === "http");
    return `${host ? `${scheme ?? "https"}://${host}` : ""}${text(document.basePath)}`;
  }
  const source = [get.servers, path.servers, document.servers].find((entry) => array(entry).length);
  const server = object(array(source)[0]);
  return text(server.url).replace(/\{([^}]+)\}/g, (placeholder, name: string) =>
    text(object(object(server.variables)[name]).default) || placeholder,
  );
}

export function parseOpenApi(source: string): OpenApiOperation[] {
  if (new TextEncoder().encode(source).length > MAX_OPENAPI_BYTES) throw new Error("JSON 文件不能超过 2 MiB");
  let document: JsonObject;
  try {
    document = object(JSON.parse(source.replace(/^\uFEFF/, "")));
  } catch {
    throw new Error("请输入有效的 OpenAPI JSON");
  }
  const swagger = document.swagger === "2.0";
  if (!swagger && !/^3\./.test(text(document.openapi))) throw new Error("支持 OpenAPI 3.x 或 Swagger 2.0 JSON");
  const operations: OpenApiOperation[] = [];
  for (const [path, item] of Object.entries(object(document.paths))) {
    const pathItem = object(item);
    const get = object(pathItem.get);
    if (!Object.hasOwn(pathItem, "get")) continue;
    const operationId = text(get.operationId);
    const description = text(get.summary) || text(get.description) || `GET ${path}`;
    const draft: OpenApiOperation = {
      path, label: description, operationId, description: description.slice(0, 512),
      server: serverOf(document, pathItem, get, swagger), parameters: [], responsePaths: [],
    };
    try {
      if (Object.hasOwn(pathItem, "$ref") || Object.hasOwn(get, "requestBody") || !/^\/(?!\/)[^{}?#\\]*$/.test(path)) {
        throw new Error("仅支持固定路径、无请求体的 GET 接口");
      }
      if (path.split("/").some((part) => /^\.{1,2}$/.test(decodeURIComponent(part)))) {
        throw new Error("接口路径不能包含相对目录");
      }
      draft.parameters = readParameters(document, pathItem.parameters, get.parameters);
      draft.responsePaths = responsePaths(document, get.responses, swagger);
    } catch (error) {
      draft.unavailable = (error as Error).message;
    }
    operations.push(draft);
  }
  if (operations.length === 0) throw new Error("文档中没有 GET 接口");
  return operations;
}

export function importEndpoint(base: string, path: string): string {
  const address = base.trim();
  if (!/^https?:\/\//i.test(address) || /[{}]/.test(address)) throw new Error("请填写完整的 HTTP(S) 服务地址");
  const url = new URL(address);
  if (url.username || url.password || url.search || url.hash || !url.hostname) {
    throw new Error("服务地址不能包含凭据、查询串或片段");
  }
  const endpoint = `${url.origin}${url.pathname.replace(/\/+$/, "")}${path}`;
  if (endpoint.length > 255) throw new Error("接口地址不能超过 255 个字符");
  return endpoint;
}

export function importedToolName(systemName: string, operation: OpenApiOperation): string {
  const slug = (value: string) => {
    const cleaned = value.toLowerCase().replace(/[^a-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "");
    return /^[a-z]/.test(cleaned) ? cleaned : cleaned ? `api_${cleaned}` : "api";
  };
  return `${slug(systemName).slice(0, 40)}.${slug(operation.operationId || operation.path).slice(0, 55)}`;
}
