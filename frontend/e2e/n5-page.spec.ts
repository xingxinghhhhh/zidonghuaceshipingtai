import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { spawnSync } from "node:child_process";
import path from "node:path";

const projectRoot = path.resolve(__dirname, "../..");
const username = "n5-page-e2e-admin";
const password = process.env.TESTOPS_E2E_PASSWORD ?? `${randomUUID().replaceAll("-", "")}A1!`;

test.beforeAll(() => {
  const bootstrap = spawnSync(
    "docker",
    ["compose", "exec", "-T", "api", "python", "-m", "backend.app.bootstrap", "--username", username, "--password-stdin"],
    { cwd: projectRoot, input: `${password}\n`, encoding: "utf8" },
  );
  if (bootstrap.status !== 0) {
    throw new Error(`Test account bootstrap failed: ${bootstrap.stderr || bootstrap.stdout}`);
  }
});

test("project admin can configure a secret and execute an api-case-v2 report", async ({ page }) => {
  const stamp = Date.now();
  const projectName = `N5 页面 E2E ${stamp}`;
  const secretValue = `n5-page-secret-${stamp}`;

  await page.goto("/login");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码").fill(password);
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page).toHaveURL(/\/$/);

  await page.getByLabel("项目名称").fill(projectName);
  await page.getByRole("button", { name: "创建项目" }).click();
  await expect(page.getByText(projectName)).toBeVisible();

  await page.getByRole("button", { name: "创建环境" }).click();
  await expect(page.getByText("环境已就绪，可以配置变量或安全凭证。")).toBeVisible();

  await page.getByLabel("变量值").fill("page-e2e-tenant");
  await page.getByRole("button", { name: "保存变量" }).click();
  await expect(page.getByText("普通变量已保存。")).toBeVisible();

  await page.getByLabel("凭证值").fill(secretValue);
  await page.getByRole("button", { name: "保存安全凭证" }).click();
  await expect(page.getByText("安全凭证已保存；明文不会回显，也不会写入报告。")).toBeVisible();
  await expect(page.getByLabel("凭证值")).toHaveValue("");
  await expect(page.locator("body")).not.toContainText(secretValue);
  await expect(page.getByText("api_token")).toBeVisible();
  await expect(page.getByText("已配置 · 明文不可读取")).toBeVisible();

  await page.getByRole("link", { name: /进入 API 用例/ }).click();
  await expect(page).toHaveURL(/\/cases\?/);
  await page.getByLabel("用例名称").fill(`页面 v2 用例 ${stamp}`);
  await page.getByRole("checkbox", { name: "使用 api-case-v2 安全凭证引用" }).check();
  await page.getByRole("button", { name: "保存用例 v2" }).click();
  await expect(page.getByText(/用例 v2（含安全凭证引用）.*已保存，可以提交运行任务。/)).toBeVisible();

  await page.getByRole("link", { name: /进入运行报告/ }).click();
  await expect(page).toHaveURL(/\/runs\?/);
  await page.getByRole("button", { name: "启动一次运行" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("passed", { timeout: 120_000 });
  await expect(page.getByText("证据文件 4/4")).toBeVisible();
  await expect(page.getByText("request-response.json")).toBeVisible();
  await expect(page.getByText("execution.log")).toBeVisible();
  await expect(page.locator("body")).not.toContainText(secretValue);
});
