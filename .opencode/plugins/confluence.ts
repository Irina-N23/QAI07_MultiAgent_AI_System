import { Plugin } from "@opencode/plugin"
import { readFileSync } from "node:fs"
import { join } from "node:path"

type ConfluenceEnv = {
    url?: string
    email?: string
    token?: string
}

/**
 * Читает KEY=VALUE из .env в каталоге проекта.
 * OpenCode не загружает .env автоматически, поэтому делаем это сами.
 */
function readDotEnv(directory: string): ConfluenceEnv {
    let content: string
    try {
        content = readFileSync(join(directory, ".env"), "utf8")
    } catch {
        return {}
    }

    const values: Record<string, string> = {}

    for (const rawLine of content.split(/\r?\n/)) {
        const line = rawLine.trim()
        if (!line || line.startsWith("#")) continue

        const withoutExport = line.startsWith("export ") ? line.slice(7).trim() : line
        const separator = withoutExport.indexOf("=")
        if (separator <= 0) continue

        const key = withoutExport.slice(0, separator).trim()
        let value = withoutExport.slice(separator + 1).trim()

        const quoted =
            (value.startsWith('"') && value.endsWith('"') && value.length > 1) ||
            (value.startsWith("'") && value.endsWith("'") && value.length > 1)

        if (quoted) {
            value = value.slice(1, -1)
        } else {
            const comment = value.indexOf(" #")
            if (comment !== -1) value = value.slice(0, comment).trim()
        }

        values[key] = value
    }

    return {
        url: values.CONFLUENCE_URL,
        email: values.CONFLUENCE_EMAIL,
        token: values.CONFLUENCE_API_TOKEN
    }
}

function confluenceEnv(directory: string) {
    const fileEnv = readDotEnv(directory)

    // Окружение сервера имеет приоритет, .env — резервный источник.
    const baseUrl = (process.env.CONFLUENCE_URL ?? fileEnv.url)?.replace(/\/+$/, "")
    const email = process.env.CONFLUENCE_EMAIL ?? fileEnv.email
    const token = process.env.CONFLUENCE_API_TOKEN ?? fileEnv.token

    if (!baseUrl || !email || !token) {
        throw new Error(
            `Не заданы переменные окружения Confluence: CONFLUENCE_URL, CONFLUENCE_EMAIL, CONFLUENCE_API_TOKEN. ` +
                `Проверены окружение сервера OpenCode и файл ${join(directory, ".env")}`
        )
    }

    return {
        baseUrl,
        auth: Buffer.from(`${email}:${token}`).toString("base64")
    }
}

export default Plugin.define({
    id: "confluence",

    async setup(ctx) {
        const directory = ctx.location.directory

        await ctx.tool.transform((editor) => {
            editor.add({
                name: "confluence_get_page",
                description: "Получить страницу Confluence по pageId",
                input: {
                    type: "object",
                    properties: {
                        pageId: { type: "string", minLength: 1 }
                    },
                    required: ["pageId"],
                    additionalProperties: false
                },
                options: { codemode: true },
                execute: async (input, context) => {
                    const { pageId } = input as { pageId: string }
                    const { baseUrl, auth } = confluenceEnv(directory)

                    const response = await fetch(
                        `${baseUrl}/wiki/api/v2/pages/${encodeURIComponent(pageId)}?body-format=storage`,
                        {
                            method: "GET",
                            headers: {
                                Authorization: `Basic ${auth}`,
                                Accept: "application/json"
                            },
                            signal: context.signal
                        }
                    )

                    if (!response.ok) {
                        throw new Error(
                            `Confluence API error: ${response.status} ${response.statusText}`
                        )
                    }

                    return { content: JSON.stringify(await response.json()) }
                }
            })
        })
    }
})
