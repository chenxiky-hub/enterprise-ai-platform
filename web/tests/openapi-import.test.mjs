import assert from "node:assert/strict";
import test from "node:test";

import { importedToolName, importEndpoint, parseOpenApi } from "../src/views/mcp/parseOpenApi.ts";

test("imports OpenAPI GET parameters, local references, server override and JSON response paths", () => {
  const source = {
    openapi: "3.1.0",
    servers: [{ url: "https://fallback.example.test" }],
    components: {
      parameters: { "Order/ID": { in: "query", name: "orderId", required: true, schema: { type: "string" } } },
      schemas: {
        Order: { type: "object", properties: { status: { type: "string" } } },
      },
    },
    paths: {
      "/orders": {
        parameters: [{ in: "query", name: "limit", schema: { type: "integer" } }],
        get: {
          operationId: "Order Status",
          servers: [{ url: "https://{region}.example.test/v1", variables: { region: { default: "oms" } } }],
          parameters: [
            { "$ref": "#/components/parameters/Order~1ID" },
            { in: "query", name: "limit", required: true, schema: { type: "integer" } },
          ],
          responses: { 200: { content: { "application/json": {
            schema: { properties: { data: { "$ref": "#/components/schemas/Order" } } },
          } } } },
        },
        post: {},
      },
      "/internal": { post: {} },
    },
  };
  const [order, extra] = parseOpenApi(JSON.stringify(source));
  assert.equal(extra, undefined);
  assert.equal(importEndpoint(order.server, order.path), "https://oms.example.test/v1/orders");
  assert.equal(importedToolName("OMS", order), "oms.order_status");
  assert.deepEqual(order.parameters.map(({ name, type, required }) => [name, type, required]), [
    ["limit", "integer", true], ["orderId", "string", true],
  ]);
  assert.deepEqual(order.responsePaths, ["data", "data.status"]);
});

test("imports Swagger 2.0 base path and query types", () => {
  const [order] = parseOpenApi(JSON.stringify({
    swagger: "2.0",
    host: "oms.example.test:8443",
    schemes: ["https"],
    basePath: "/v2",
    paths: { "/orders": { get: {
      parameters: [{ name: "history", in: "query", type: "boolean" }],
      responses: { 200: { schema: { properties: { data: { type: "array" } } } } },
    } } },
  }));
  assert.equal(importEndpoint(order.server, order.path), "https://oms.example.test:8443/v2/orders");
  assert.equal(order.parameters[0].type, "boolean");
  assert.deepEqual(order.responsePaths, ["data"]);
});

test("does not offer unsupported calls or unsafe server addresses for import", () => {
  const paths = {
    "/orders/{id}": { get: {} },
    "/orders/../private": { get: {} },
    "/filter": { get: { parameters: [{ in: "query", name: "ids", schema: { type: "array" } }] } },
    "/external": { get: { parameters: [{ "$ref": "https://other.example.test/params.json" }] } },
    "/cookie": { get: { parameters: [{ name: "session", in: "cookie", required: true }] } },
    "/update": { put: {} },
    "/ready": { get: {} },
  };
  const operations = parseOpenApi(JSON.stringify({ openapi: "3.0.3", paths }));
  assert.deepEqual(operations.filter((operation) => !operation.unavailable).map(({ path }) => path), ["/ready"]);
  assert.throws(() => importEndpoint("https://user:secret@example.test", "/ready"), /凭据/);
  assert.throws(() => importEndpoint("/v1", "/ready"), /完整/);
  assert.throws(() => parseOpenApi("{}"), /OpenAPI/);
});
