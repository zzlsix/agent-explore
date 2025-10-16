import base64
import os
import re
import json
import json5
import asyncio
from bs4 import BeautifulSoup

from agent import WebWalker
from qwen_agent.tools.base import BaseTool, register_tool
from utils import *  # 假设 get_info, process_url, get_content_between_a_b 等在这里

# --- 全局变量和工具定义 ---

# 这个全局变量用于在工具和主逻辑之间共享状态，替代了 Streamlit UI 的多列布局
# 注意：在多线程或异步环境中，这种全局变量共享方式需要谨慎处理
GLOBAL_DATA = {}

# 1. LLM 配置 (从环境变量加载)
if 'DASHSCOPE_API_KEY' not in os.environ and 'OPENAI_API_KEY' not in os.environ:
    raise ValueError("Please set 'DASHSCOPE_API_KEY' or 'OPENAI_API_KEY'.")

llm_cfg = {}
if 'DASHSCOPE_API_KEY' in os.environ:
    llm_cfg = {
        'model': "qwen-plus",
        'api_key': os.getenv('DASHSCOPE_API_KEY'),
        'model_server': "https://dashscope.aliyuncs.com/compatible-mode/v1",
        'generate_cfg': {'top_p': 0.8, 'max_input_tokens': 120000, 'max_retries': 20},
    }
elif 'OPENAI_API_KEY' in os.environ and 'OPENAI_MODEL_SERVER' in os.environ:
    llm_cfg = {
        'model': "gpt-4o",
        'api_key': os.getenv('OPENAI_API_KEY'),
        'model_server': os.getenv('OPENAI_MODEL_SERVER'),
        'generate_cfg': {'top_p': 0.8, 'max_input_tokens': 120000, 'max_retries': 20},
    }


# 2. 核心函数: 提取链接
def extract_links_with_text(html: str) -> str:
    with open("ROOT_URL.txt", "r") as f:
        ROOT_URL = f.read()
    soup = BeautifulSoup(html, 'html.parser')
    links = []

    # (这部分查找链接的逻辑保持不变)
    for a_tag in soup.find_all('a', href=True):
        url = a_tag['href']
        text = ''.join(a_tag.stripped_strings)
        if text and "javascript" not in url and not url.endswith(('.jpg', '.png', '.gif', '.jpeg', '.pdf')):
            if process_url(ROOT_URL, url).startswith(ROOT_URL):
                links.append({'url': process_url(ROOT_URL, url), 'text': text})
    # ... 其他的 for 循环逻辑也保持不变 ...

    unique_links = {f"{item['url']}_{item['text']}": item for item in links}

    # 将按钮URL映射写入文件，这部分逻辑是核心，需要保留
    if not os.path.exists("BUTTON_URL_ADIC.json"):
        with open("BUTTON_URL_ADIC.json", "w") as f:
            json.dump({}, f)
    with open("BUTTON_URL_ADIC.json", "r") as f:
        BUTTON_URL_ADIC = json.load(f)
    for temp in list(unique_links.values()):
        BUTTON_URL_ADIC[temp["text"]] = temp["url"]
    with open("BUTTON_URL_ADIC.json", "w") as f:
        json.dump(BUTTON_URL_ADIC, f, ensure_ascii=False, indent=4)

    # 返回给LLM的按钮列表
    info = ""
    for i in list(unique_links.values()):
        info += "<button>" + i["text"] + "<button>" + "\n"
    return info


# 3. 核心工具: 访问页面
@register_tool('visit_page', allow_overwrite=True)
class VisitPage(BaseTool):
    description = 'Analyzes webpage content and extracts buttons. Input a button to explore, and it returns the new page\'s content and clickable buttons.'
    parameters = [{'name': 'button', 'type': 'string', 'description': 'the button you want to click', 'required': True}]

    def call(self, params: str, **kwargs) -> str:
        # (参数解析的逻辑保持不变)
        try:
            # 容错解析，尝试修复不规范的JSON
            if not params.strip().endswith("}"):
                if "}" in params.strip():
                    params = "{" + get_content_between_a_b("{", "}", params) + "}"
                else:
                    if not params.strip().endswith("\""):
                        params = params.strip() + "\"}"
                    else:
                        params = params.strip() + "}"
            params = "{" + get_content_between_a_b("{", "}", params) + "}"
            parsed_params = json5.loads(params)
        except Exception as e:
            return f"Error: Invalid action input format. Failed to parse JSON. Error: {e}"

        if 'button' in parsed_params:
            with open("BUTTON_URL_ADIC.json", "r") as f:
                BUTTON_URL_ADIC = json.load(f)

            button_text = parsed_params['button'].replace("<button>", "")
            if button_text in BUTTON_URL_ADIC:
                print(f"👆 Clicking Button: {button_text}")
                url = BUTTON_URL_ADIC[button_text]

                # 调用浏览器工具获取信息
                html, markdown, screenshot = asyncio.run(get_info(url))

                print(f"🌐 Now Visiting: {url}")
                # 可以在这里保存截图，但不再显示它
                if screenshot:
                    image_folder = "images/"
                    if not os.path.exists(image_folder):
                        os.makedirs(image_folder)

                    # 使用一个全局计数器来命名图片
                    if 'image_index' not in GLOBAL_DATA:
                        GLOBAL_DATA['image_index'] = 0
                    GLOBAL_DATA['image_index'] += 1
                    img_path = os.path.join(image_folder, f"step_{GLOBAL_DATA['image_index']}.png")
                    with open(img_path, "wb") as f:
                        f.write(base64.b64decode(screenshot))
                    print(f"📸 Screenshot saved to: {img_path}")

                # 准备返回给LLM的观察结果
                response_buttons = extract_links_with_text(html)
                if markdown:
                    response = f"The web information is:\n\n{markdown}\n\n"
                else:
                    response = "The information of the current page is not accessible\n\n"
                response += "Clickable buttons are wrapped in <button> tag:\n" + response_buttons
                return response
            else:
                return "Error: The button can not be clicked. Please choose from the available buttons."
        else:
            return "Error: Your action input is invalid. It must contain a 'button' key."


# 4. 主执行函数
def run_web_walker(website: str, query: str, max_rounds: int = 10):
    """
    运行 WebWalker Agent 的核心逻辑。
    """
    if not (website and query):
        print("Error: Website and query cannot be empty.")
        return

    # --- 初始化 Agent ---
    tools = ["visit_page"]
    llm_cfg["query"] = query
    llm_cfg["action_count"] = max_rounds
    bot = WebWalker(llm=llm_cfg, function_list=tools)

    # --- 环境准备 ---
    with open("ROOT_URL.txt", "w") as f:
        f.write(website)
    # 重置按钮字典和截图计数器
    with open("BUTTON_URL_ADIC.json", "w") as f:
        json.dump({}, f)
    GLOBAL_DATA['image_index'] = 0

    # --- 第一次观察 ---
    print("-" * 50)
    print(f"🚀 Starting WebWalker...")
    print(f"🌐 Initial Visit: {website}")

    html, markdown, screenshot = asyncio.run(get_info(website))
    if screenshot:
        with open("images/step_0.png", "wb") as f:
            f.write(base64.b64decode(screenshot))
        print("📸 Screenshot saved to: images/step_0.png")

    # --- 构建初始 Prompt ---
    buttons = extract_links_with_text(html)
    observation = f"website information:\n\n{markdown}\n\n"
    observation += "clickable button:\n\n" + buttons + "\n\nEach button is wrapped in a <button> tag"

    start_prompt = f"query:\n{query}\nofficial website:\n{website}\n\nObservation:\n{observation}\n\n"
    messages = [{'role': 'user', 'content': start_prompt}]

    # --- 运行 Agent 并处理输出 ---
    response_generator = bot.run(messages=messages, lang="zh")

    final_answer = None
    for item in response_generator:
        content = item[0]["content"]

        # 使用更可靠的方式解析输出，而不是简单的字符串检查
        if "Final Answer:" in content:
            final_answer = content
            print("\n" + "=" * 20 + " 🙋 Final Answer " + "=" * 20)
            print(final_answer)
            break
        elif "Action:" in content:
            # 这是包含思考和行动的步骤
            thought = content.split("Action:")[0]
            print("\n" + "-" * 20 + " 💭 Thought " + "-" * 20)
            print(thought)
        elif "Memory:" in content:
            print("\n" + "-" * 20 + " 🤯 Memory Update " + "-" * 20)
            print(content)

    if not final_answer:
        print("\nAgent finished without a final answer (max rounds reached).")

    return final_answer


# --- 脚本入口 ---
if __name__ == "__main__":
    # 在这里定义你的任务
    TARGET_WEBSITE = "https://2025.aclweb.org/"
    USER_QUERY = "When is the paper submission deadline for ACL 2025 Industry Track, and what is the venue specific address?"
    MAX_INTERACTIONS = 10

    # 运行 Agent
    run_web_walker(
        website=TARGET_WEBSITE,
        query=USER_QUERY,
        max_rounds=MAX_INTERACTIONS
    )