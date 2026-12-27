import { useId, useRef, useState } from "react";
import { ChevronDown, Copy, Plug, X } from "lucide-react";
import { auth, mcpUrl, mcpUsesCurrentSession } from "./api";
import "./mcp-setup.css";

export default function McpSetup({ signedIn }: { signedIn: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const [feedback, setFeedback] = useState({ url: "", token: "" });

  async function copy(kind: "url" | "token") {
    const value = kind === "url" ? mcpUrl : auth();
    let message: string;
    try {
      if (!value) {
        message = "Sign in to Twiggy Genie to copy your token.";
      } else {
        await navigator.clipboard.writeText(value);
        message = kind === "url" ? "MCP URL copied." : "Token copied.";
      }
    } catch {
      message =
        kind === "url"
          ? "Copy the URL from the text above."
          : "Could not copy the token. Allow clipboard access and try again.";
    }
    setFeedback((current) => ({ ...current, [kind]: message }));
  }

  return (
    <>
      <button
        type="button"
        className="mcp-trigger"
        aria-haspopup="dialog"
        onClick={() => {
          setFeedback({ url: "", token: "" });
          dialog.current?.showModal();
        }}
      >
        <Plug aria-hidden="true" size={17} />
        <span>MCP setup</span>
      </button>
      <dialog ref={dialog} className="mcp-dialog" aria-labelledby={title}>
        <div className="mcp-heading">
          <div>
            <h2 id={title}>Connect Twiggy Genie via MCP</h2>
            <p>
              Use your Twiggy cart, menus, and orders from another assistant.
            </p>
          </div>
          <form method="dialog">
            <button
              type="submit"
              className="mcp-close"
              aria-label="Close MCP setup"
            >
              <X aria-hidden="true" size={20} />
            </button>
          </form>
        </div>
        <div className="mcp-body">
          <div className="mcp-endpoint">
            <div>
              <b>MCP server URL</b>
              <code>{mcpUrl}</code>
            </div>
            <button
              type="button"
              className="mcp-copy"
              onClick={() => copy("url")}
            >
              <Copy aria-hidden="true" size={15} />
              Copy URL
            </button>
          </div>
          <div className="mcp-feedback" role="status">
            {feedback.url}
          </div>
          <details open>
            <summary>
              ChatGPT <ChevronDown aria-hidden="true" size={17} />
            </summary>
            <div className="mcp-steps">
              <ol>
                <li>
                  In ChatGPT on the web, open{" "}
                  <b>Plugins → + → Add custom MCP server</b>.
                </li>
                <li>
                  Name it <b>Twiggy Genie</b> and paste the MCP server URL
                  above.
                </li>
                <li>
                  Choose <b>OAuth</b>, leave manual client credentials blank,
                  and create the plugin.
                </li>
                <li>
                  Sign in with your Twiggy account when prompted. In a new chat,
                  type <b>@</b> and select <b>Twiggy Genie</b>.
                </li>
              </ol>
              <a
                href="https://developers.openai.com/plugins/deploy/connect-chatgpt"
                target="_blank"
                rel="noreferrer"
              >
                ChatGPT setup guide
              </a>
            </div>
          </details>
          <details>
            <summary>
              Claude <ChevronDown aria-hidden="true" size={17} />
            </summary>
            <div className="mcp-steps">
              <ol>
                <li>
                  In your personal Claude account, open <b>Connectors</b> and
                  choose <b>Add custom connector</b> or{" "}
                  <b>Add → Custom → Web</b>.
                </li>
                <li>
                  Name it <b>Twiggy Genie</b> and paste the MCP server URL
                  above.
                </li>
                <li>
                  Set the sign-in method to <b>API key</b> and <b>Send as</b> to{" "}
                  <b>Authorization: Bearer</b>. Paste your Twiggy token from
                  below into the key field.
                </li>
                <li>
                  Add the connector and enable it from the chat composer’s
                  connector menu.
                </li>
              </ol>
              <a
                href="https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp"
                target="_blank"
                rel="noreferrer"
              >
                Claude setup guide
              </a>
            </div>
          </details>
          <details>
            <summary>
              Gemini <ChevronDown aria-hidden="true" size={17} />
            </summary>
            <div className="mcp-steps">
              <h3>Gemini CLI</h3>
              <ol>
                <li>
                  Copy your Twiggy token below. In the terminal where you’ll
                  start Gemini CLI, set <code>TWIGGY_MCP_TOKEN</code> to that
                  token. In PowerShell, run these commands and paste it when
                  prompted.
                  <pre>
                    <code>{`$twiggyTokenInput = Read-Host "Paste your Twiggy token" -AsSecureString
$env:TWIGGY_MCP_TOKEN = [System.Net.NetworkCredential]::new("", $twiggyTokenInput).Password`}</code>
                  </pre>
                </li>
                <li>
                  Add this server to <code>~/.gemini/settings.json</code>. If
                  you already have an <code>mcpServers</code> section, add
                  <code> twiggy-genie</code> inside it.
                  <pre>
                    <code>
                      {JSON.stringify(
                        {
                          mcpServers: {
                            "twiggy-genie": {
                              httpUrl: mcpUrl,
                              headers: {
                                Authorization: "Bearer ${TWIGGY_MCP_TOKEN}",
                              },
                            },
                          },
                        },
                        null,
                        2,
                      )}
                    </code>
                  </pre>
                </li>
                <li>
                  Run <code>gemini</code> from that terminal, then enter{" "}
                  <code>/mcp</code> to see the connected tools.
                </li>
              </ol>
              <a
                href="https://geminicli.com/docs/tools/mcp-server/"
                target="_blank"
                rel="noreferrer"
              >
                Gemini CLI setup guide
              </a>
              <h3>Gemini web app</h3>
              <p>
                Twiggy’s browser connection requires Gemini’s OAuth callback to
                be enabled on the backend. Use Gemini CLI for now.
              </p>
              <a
                href="https://support.google.com/gemini/answer/17209137"
                target="_blank"
                rel="noreferrer"
              >
                Gemini web app requirements
              </a>
            </div>
          </details>
          <details>
            <summary>
              Other MCP clients <ChevronDown aria-hidden="true" size={17} />
            </summary>
            <div className="mcp-steps">
              <ol>
                <li>
                  Add a remote server using the <b>Streamable HTTP</b> transport
                  and the URL above.
                </li>
                <li>
                  Use the client’s private credential settings to send{" "}
                  <code>Authorization: Bearer &lt;your Twiggy token&gt;</code>.
                </li>
                <li>
                  Enable Twiggy Genie’s tools and start with a menu search.
                  Clients that only offer OAuth need a supported OAuth callback.
                </li>
              </ol>
            </div>
          </details>
          <section
            className="mcp-credentials"
            aria-labelledby={`${title}-token`}
          >
            <h3 id={`${title}-token`}>Twiggy token</h3>
            <p>
              This token grants access to your Twiggy account and expires 24
              hours after sign-in. Use it only in a trusted personal client’s
              credential field.
            </p>
            {!mcpUsesCurrentSession ? (
              <small>
                Get your token from{" "}
                <a
                  href="https://twiggy-genie-staging.vercel.app/"
                  target="_blank"
                  rel="noreferrer"
                >
                  Twiggy Genie staging
                </a>
                . Sign in there and open MCP setup.
              </small>
            ) : signedIn ? (
              <button
                type="button"
                className="mcp-copy"
                onClick={() => copy("token")}
              >
                <Copy aria-hidden="true" size={15} /> Copy my Twiggy token
              </button>
            ) : (
              <small>Sign in to Twiggy Genie to copy your token here.</small>
            )}
            <div className="mcp-feedback" role="status">
              {feedback.token}
            </div>
          </section>
          <p className="mcp-example">
            <b>Try it:</b> “Find vegetarian dishes in Bengaluru with Twiggy
            Genie.”
          </p>
        </div>
      </dialog>
    </>
  );
}
