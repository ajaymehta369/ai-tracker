import mss
import mss.tools
from PIL import Image, ImageChops
import pytesseract
import ollama
import threading
import queue
import time
import os
import json
import logging
import pyautogui
import subprocess 

# --- Configuration ---
SCREENSHOT_DIR = "data/screenshots"
LOG_FILE = "data/workflow_log.jsonl"
AUTOMATIONS_FILE = "data/automations.json"
MODEL_NAME = "phi3:mini"
CHECK_INTERVAL_SECONDS = 2.0
CHANGE_THRESHOLD = 3.0
MIN_ACTIONS_FOR_ANALYSIS = 5 # Needs at least 5 actions

# --- Setup ---
os.makedirs(SCREENSHOT_DIR, exist_ok=True)
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(threadName)s - %(message)s')

# --- ADD THIS LINE (UPDATE TO YOUR TESSERACT PATH) ---
pytesseract.pytesseract.tesseract_cmd = r"D:\ajay mehta\lovelife\tesseract.exe"


class AssistantController:
    """
    The main "backend" class for the full R1 + R2 project.
    """
    def __init__(self, message_queue):
        self.message_queue = message_queue
        self.watcher_thread = None
        self.interpreter_thread = None
        self.analysis_thread = None
        
        self.stop_event = threading.Event()
        self.screenshot_queue = queue.Queue()
        self.action_history = []
        self.client = ollama.Client()

    def _log_to_gui(self, message):
        logging.info(message)
        self.message_queue.put(message)

    def _calculate_image_difference(self, img1, img2):
        if img1.size != img2.size or img1.mode != img2.mode:
            return 100.0
        diff = ImageChops.difference(img1, img2)
        diff = diff.convert('L')
        non_zero_pixels = 0
        for pixel in diff.getdata():
            if pixel > 30:
                non_zero_pixels += 1
        total_pixels = img1.size[0] * img1.size[1]
        return (non_zero_pixels / total_pixels) * 100

    # --- Thread 1: Watcher (Round 1) ---
    def _watcher_loop(self):
        self._log_to_gui("Watcher thread started.")
        last_image = None
        with mss.mss() as sct:
            monitor = sct.monitors[1]
            while not self.stop_event.is_set():
                try:
                    sct_img = sct.grab(monitor)
                    current_image = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                    if last_image:
                        diff_percent = self._calculate_image_difference(last_image, current_image)
                        if diff_percent > CHANGE_THRESHOLD:
                            timestamp = int(time.time())
                            filename = f"frame_{timestamp}.png"
                            filepath = os.path.join(SCREENSHOT_DIR, filename)
                            current_image.save(filepath)
                            self._log_to_gui(f"Change detected ({diff_percent:.2f}%). Saved {filename}")
                            self.screenshot_queue.put(filepath)
                            last_image = current_image
                    else:
                        last_image = current_image
                        self._log_to_gui("Watcher initialized with first frame.")
                    
                    self.stop_event.wait(CHECK_INTERVAL_SECONDS)

                except Exception as e:
                    self._log_to_gui(f"Error in watcher thread: {e}")
                    self.stop_event.wait(5)
        self._log_to_gui("Watcher thread stopped.")

    # --- Thread 2: Interpreter (Round 1 - Strict Prompt) ---
    def _interpreter_loop(self):
        self._log_to_gui("Interpreter thread started.")
        while not self.stop_event.is_set():
            try:
                filepath = self.screenshot_queue.get(timeout=1.0)
                
                self._log_to_gui(f"Processing {filepath}...")
                img = Image.open(filepath)
                ocr_text = pytesseract.image_to_string(img)
                
                if not ocr_text.strip():
                    self._log_to_gui(f"No text found in {filepath}. Skipping.")
                    self.screenshot_queue.task_done()
                    continue

                context = "\n".join(self.action_history[-3:])
                
                prompt = f"""
You are an AI assistant. Your job is to describe the user's *single action* based on the text on their screen.
Respond ONLY with a valid JSON object.
Format: {{"current_action": "...", "pattern_suggestion": "None"}}

**RULES:**
1.  FOCUS ON ACTION. What did the user *just do*?
2.  BE SPECIFIC. "User typed 'notepad' in search bar" is GOOD. "User typed on a keyboard" is BAD and USELESS.
3.  "User clicked 'Save' button" is GOOD. "User is viewing files" is BAD and USELESS.
4.  If the screen text is a search bar, say "User typed '...' in search bar."
5.  If the screen text is a text editor, say "User typed '...' in Notepad."
6.  If the screen text is a browser address bar, say "User typed URL '...'."

Context of last action: {context}
Current screen text:
---
{ocr_text}
---

Describe the user's *single, specific, recent action*:
"""
                response = self.client.chat(
                    model=MODEL_NAME,
                    messages=[{'role': 'user', 'content': prompt}],
                    options={'temperature': 0.0}, 
                    format="json"
                )
                
                response_text = response['message']['content']
                data = json.loads(response_text)
                
                log_entry = {
                    "timestamp": int(time.time()),
                    "screenshot": filepath,
                    "ocr_text_snippet": ocr_text[:200] + "...",
                    "llm_analysis": data
                }
                
                action = data.get('current_action', 'Unknown action').lower()

                useless_phrases = ["viewing a list", "organizing files", "viewing files", "typing on a keyboard", "user is typing"]
                if any(phrase in action for phrase in useless_phrases):
                    self._log_to_gui(f"Skipping vague action: {action}")
                    self.screenshot_queue.task_done()
                    continue

                with open(LOG_FILE, 'a') as f:
                    f.write(json.dumps(log_entry) + '\n')
                    
                self._log_to_gui(f"Logged action: {data.get('current_action')}")
                
                self.action_history.append(data.get('current_action'))
                if len(self.action_history) > 10:
                    self.action_history.pop(0)

                self.screenshot_queue.task_done()
                
            except queue.Empty:
                continue 
            except json.JSONDecodeError as e:
                self._log_to_gui(f"Failed to decode LLM JSON response: {response_text}")
                self.screenshot_queue.task_done()
            except Exception as e:
                self._log_to_gui(f"Error in interpreter thread: {e}")
                if 'filepath' in locals():
                    self.screenshot_queue.task_done()
                time.sleep(1)
        self._log_to_gui("Interpreter thread stopped.")

    # --- Thread 3: Analyzer (Saves to Dashboard - Robust Prompt) ---
    def _analyzer_loop(self):
        self._log_to_gui("Analysis thread started...")
        actions = []
        try:
            with open(LOG_FILE, 'r') as f:
                for line in f:
                    entry = json.loads(line)
                    action = entry.get('llm_analysis', {}).get('current_action')
                    if action:
                        actions.append(action)
        except FileNotFoundError:
            self._log_to_gui(f"Log file not found: {LOG_FILE}. Run the watcher first.")
            return
        except Exception as e:
            self._log_to_gui(f"Error reading log file: {e}")
            return

        if len(actions) < MIN_ACTIONS_FOR_ANALYSIS:
            self._log_to_gui(f"Not enough data. Found {len(actions)} actions, need {MIN_ACTIONS_FOR_ANALYSIS}.")
            return

        self._log_to_gui(f"Found {len(actions)} actions. Sending to LLM to find workflow...")
        action_list_str = "\n".join(f"- {action}" for action in actions)
        
        prompt = f"""
You are a workflow analysis AI. A user has provided a log of their actions.
Identify the single most obvious, repetitive, automatable task.

Respond ONLY with a plain text description of the workflow.
Do not add any preamble like "Here is the workflow:".
If no clear pattern is found, just say "No repetitive workflow detected."

Example: "Open Notepad, type 'Hello', save the file, and close the window."

User Action Log:
{action_list_str}

Your Description of the Workflow:
"""
        try:
            response = self.client.chat(
                model=MODEL_NAME,
                messages=[{'role': 'user', 'content': prompt}],
                options={'temperature': 0.0}
            )
            
            description = response['message']['content'].strip()

            if not description or "no repetitive" in description.lower():
                self._log_to_gui("LLM could not find a repetitive workflow.")
                return

            name_words = description.split()
            name = " ".join(name_words[:6]) + "..."
            
            self._log_to_gui(f"Workflow Found: {name}")
            self._log_to_gui(f"Description: {description}")
            
            self.save_automation(name, description)

        except Exception as e:
            self._log_to_gui(f"Failed to get analysis from LLM: {e}")

    def save_automation(self, name, description):
        """Saves a new automation to the JSON file."""
        automations = self.load_automations()
        automations[name] = description
        
        try:
            with open(AUTOMATIONS_FILE, 'w') as f:
                json.dump(automations, f, indent=2)
            self._log_to_gui(f"Successfully saved automation: {name}")
        except Exception as e:
            self._log_to_gui(f"Failed to save automation: {e}")

    # --- Public Control Methods (Round 1) ---
    
    def start(self):
        """Starts the watcher and interpreter threads."""
        self.stop_event.clear()
        
        self.watcher_thread = threading.Thread(target=self._watcher_loop, name="Watcher")
        self.watcher_thread.daemon = True
        self.watcher_thread.start()
        
        self.interpreter_thread = threading.Thread(target=self._interpreter_loop, name="Interpreter")
        self.interpreter_thread.daemon = True
        self.interpreter_thread.start()
        
        self._log_to_gui("Assistant started. Watching screen...")

    def stop(self):
        """Signals all threads to stop."""
        self.stop_event.set()
        self._log_to_gui("Stopping assistant...")

    def run_analysis(self):
        """Starts the analysis thread."""
        self.analysis_thread = threading.Thread(target=self._analyzer_loop, name="Analyzer")
        self.analysis_thread.daemon = True
        self.analysis_thread.start()

    # --- Public Control Methods (Dashboard) ---

    def load_automations(self):
        """Loads all saved automations from the JSON file."""
        try:
            with open(AUTOMATIONS_FILE, 'r') as f:
                return json.load(f)
        except FileNotFoundError:
            return {} 
        except Exception as e:
            self._log_to_gui(f"Error loading automations: {e}")
            return {}

    # --- Public Control Methods (Round 2) ---

    def _execute_automation_script(self, python_script):
        """
        Safely executes a string of Python code containing pyautogui commands.
        THIS IS THE "ACTOR".
        """
        self._log_to_gui("\n---  executing automation ---")
        script_with_imports = (
            "import pyautogui\n"
            "import time\n"
            "import subprocess\n\n"
            f"{python_script}"
        )
        self._log_to_gui(script_with_imports)
        self._log_to_gui("------------------------------")
        
        self._log_to_gui("Giving you 3 seconds to prepare...")
        time.sleep(3)
        self._log_to_gui("Automation started!")

        try:
            exec(script_with_imports, {})
            self._log_to_gui("✅ Automation completed successfully.")
            
        except Exception as e:
            self._log_to_gui(f"❌ AUTOMATION FAILED: {e}")

    def run_automation(self, workflow_text):
        """
        Converts a natural language workflow into an executable Python script
        using an LLM, then runs it.
        THIS IS THE "ACTOR" BRAIN (FINAL, STRICTEST PROMPT).
        """
        self._log_to_gui("Converting workflow to executable script...")
        
        # --- THIS IS THE FINAL, STRICTEST PROMPT ---
        prompt = f"""
You are an AI automation expert. Your job is to convert a workflow description
into a Python script using ONLY the functions listed below.

**ALLOWED FUNCTIONS:**
- `pyautogui.press('key_name')` (e.g., 'win', 'enter', 'ctrl', 'alt', 'shift', 'tab')
- `pyautogui.write('text to type exactly as shown')`
- `pyautogui.hotkey('ctrl', 's')` (Only for saving, use specific keys otherwise)
- `time.sleep(1)`

**RULES:**
1.  **ONLY use the functions listed above.** Do not invent others.
2.  Respond ONLY with the raw Python code. No markdown, no imports, no explanations.
3.  To open an application (like Notepad or Chrome):
    - ALWAYS use `pyautogui.press('win')`
    - ALWAYS use `time.sleep(1)`
    - ALWAYS use `pyautogui.write('name of app')` (e.g., 'notepad', 'chrome')
    - ALWAYS use `pyautogui.press('enter')`.
4.  **ALWAYS use `time.sleep(1)` after EVERY `pyautogui` action.** This is critical.
5.  Do not use coordinates.

**Workflow to convert:**
"{workflow_text}"

**Your Python Script (using ONLY allowed functions and rules):**
"""
        try:
            response = self.client.chat(
                model=MODEL_NAME,
                messages=[{'role': 'user', 'content': prompt}],
                options={'temperature': 0.0} # Be precise
            )
            
            automation_script = response['message']['content']
            
            # Clean up potential markdown backticks
            if automation_script.startswith("```python"):
                automation_script = automation_script[9:]
            if automation_script.endswith("```"):
                automation_script = automation_script[:-3]
            automation_script = automation_script.strip() # Remove leading/trailing spaces

            # Basic check for invalid code before executing
            if "timein" in automation_script or "subprocess" in automation_script or "pyautogui0" in automation_script:
                 self._log_to_gui(f"❌ Error: LLM generated invalid code: {automation_script}")
                 return

            automation_thread = threading.Thread(
                target=self._execute_automation_script, 
                args=(automation_script,)
            )
            automation_thread.daemon = True
            automation_thread.start()

        except Exception as e:
            self._log_to_gui(f"Failed to generate or run automation script: {e}")