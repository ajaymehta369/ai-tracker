import tkinter as tk
from tkinter import scrolledtext, messagebox, Listbox
import queue
import threading
from backend import AssistantController # Import our backend logic

class Application(tk.Frame):
    def __init__(self, master=None):
        super().__init__(master)
        self.master = master
        self.master.title("AGI Assistant - Dashboard MVP") # <-- UPDATED Title
        self.master.geometry("700x650") # <-- UPDATED Size
        self.pack(fill="both", expand=True)
        
        self.message_queue = queue.Queue()
        self.controller = AssistantController(self.message_queue)
        
        self.automations_data = {} # <-- NEW: To store all loaded workflows
        
        self.create_widgets()
        self.master.protocol("WM_DELETE_WINDOW", self.on_closing)
        
        self.master.after(100, self.check_queue)
        self.refresh_automations_list() # <-- NEW: Load automations on start

    def create_widgets(self):
        # --- Control Frame ---
        self.control_frame = tk.Frame(self)
        self.control_frame.pack(fill="x", pady=10, padx=10)

        self.start_button = tk.Button(
            self.control_frame, 
            text="Start Assistant", 
            command=self.start_assistant,
            bg="#4CAF50", fg="white", font=("Arial", 10, "bold"),
            height=2
        )
        self.start_button.pack(side="left", fill="x", expand=True, padx=5)

        self.stop_button = tk.Button(
            self.control_frame, 
            text="Stop Assistant", 
            command=self.stop_assistant, 
            state="disabled",
            bg="#f44336", fg="white", font=("Arial", 10, "bold"),
            height=2
        )
        self.stop_button.pack(side="left", fill="x", expand=True, padx=5)

        self.analyze_button = tk.Button(
            self.control_frame, 
            text="Run Pattern Analysis", 
            command=self.run_analysis,
            bg="#2196F3", fg="white", font=("Arial", 10, "bold"),
            height=2
        )
        self.analyze_button.pack(side="left", fill="x", expand=True, padx=5)
        
        # --- Automation Dashboard Frame ---
        self.auto_frame = tk.LabelFrame(self, text="Automation Dashboard", padx=10, pady=10)
        self.auto_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        self.auto_listbox = Listbox(
            self.auto_frame, 
            height=8, 
            font=("Arial", 11),
            bg="#EFEFEF"
        )
        self.auto_listbox.pack(fill="x", pady=(5, 10))
        
        self.refresh_button = tk.Button(
            self.auto_frame,
            text="Refresh List",
            command=self.refresh_automations_list,
            bg="#FFC107", fg="black", font=("Arial", 10, "bold")
        )
        self.refresh_button.pack(side="left", fill="x", expand=True, padx=5)
        
        self.run_auto_button = tk.Button(
            self.auto_frame,
            text="Run Selected Automation",
            command=self.run_selected_automation,
            bg="#E91E63", fg="white", font=("Arial", 12, "bold")
        )
        self.run_auto_button.pack(side="left", fill="x", expand=True, padx=5)

        # --- Log Display ---
        self.log_display = scrolledtext.ScrolledText(
            self, 
            state="disabled", 
            wrap=tk.WORD, 
            bg="#2B2B2B", 
            fg="#F0F0F0",
            font=("Consolas", 10),
            height=10
        )
        self.log_display.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log_display.tag_config("info", foreground="#80D0FF") 
        self.log_display.tag_config("action", foreground="#A5FF80")
        self.log_display.tag_config("analysis", foreground="#FFD700")
        self.log_display.tag_config("automation", foreground="#FF80AB")

    def log_message(self, message, tag="info"):
        """Inserts a message into the text box with a tag."""
        if "Logged action" in message:
            tag = "action"
        elif "Workflow Found" in message or "analysis" in message:
            tag = "analysis"
        elif "executing automation" in message or "Automation" in message:
            tag = "automation"

        self.log_display.config(state="normal")
        self.log_display.insert(tk.END, f"{message}\n", tag)
        self.log_display.config(state="disabled")
        self.log_display.see(tk.END)

    def check_queue(self):
        """Periodically checks the message queue from the backend."""
        try:
            while True:
                message = self.message_queue.get_nowait()
                self.log_message(message)
        except queue.Empty:
            pass
        finally:
            self.master.after(100, self.check_queue)

    def start_assistant(self):
        self.log_message("Starting assistant...", "info")
        self.controller.start()
        self.start_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.analyze_button.config(state="disabled")

    def stop_assistant(self):
        self.log_message("Stopping assistant...", "info")
        self.controller.stop()
        self.start_button.config(state="normal")
        self.stop_button.config(state="disabled")
        self.analyze_button.config(state="normal")

    def run_analysis(self):
        self.log_message("Running analysis on collected data...", "analysis")
        self.controller.run_analysis()
        self.log_message("Analysis complete. Click 'Refresh List' to see new tasks.", "analysis")
        
    def refresh_automations_list(self):
        """Loads automations from JSON and populates the listbox."""
        self.log_message("Refreshing automation list...", "info")
        self.auto_listbox.delete(0, tk.END) # Clear the list
        
        self.automations_data = self.controller.load_automations()
        
        if not self.automations_data:
            self.auto_listbox.insert(tk.END, "No automations saved yet.")
            return

        for name in self.automations_data.keys():
            self.auto_listbox.insert(tk.END, name)
            
    def run_selected_automation(self):
        """Runs the automation selected in the listbox."""
        try:
            selected_indices = self.auto_listbox.curselection()
            if not selected_indices:
                self.log_message("No automation selected.", "automation")
                return
                
            selected_name = self.auto_listbox.get(selected_indices[0])
            
            if selected_name not in self.automations_data:
                self.log_message(f"Error: '{selected_name}' not found in data.", "automation")
                return

            workflow_text = self.automations_data[selected_name]
            self.log_message(f"Starting automation for: {selected_name}", "automation")
            self.controller.run_automation(workflow_text)

        except Exception as e:
            self.log_message(f"Error running automation: {e}", "automation")

    def on_closing(self):
        if self.stop_button["state"] == "normal":
            messagebox.showwarning("Warning", "Please stop the assistant before closing.")
        else:
            self.master.destroy()

if __name__ == "__main__":
    root = tk.Tk()
    app = Application(master=root)
    app.mainloop()