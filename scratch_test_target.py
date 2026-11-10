import os

template_path = r"C:\360prt\traveling_booking_platform\code\travel_booking\travel_user\templates\vendor_dashboard.html"
content = open(template_path, "r", encoding="utf-8").read()

# Let's verify the anchor points
target_str = """        <!-- Tripway Official Seal / Partnership Footer Tag -->
        <div class="pt-2 flex items-center justify-between border-t border-transparent">
          <div class="flex items-center gap-2">
            <img alt="Tripway Logo" class="h-5 w-auto object-contain opacity-85"
              src="{% static 'image/tripway-logo.png' %}" />
            <span class="font-label-sm text-label-sm text-on-surface-variant">Verified Wilderness Partner</span>
          </div>
          <span class="text-[11px] text-secondary font-semibold">Tier 1 Expedition Outfitter</span>
        </div>
      </div>
    </div>
  </div>
</div>"""

print("Found target_str?", target_str in content)
if not target_str in content:
    # check normalized line endings
    content_norm = content.replace("\r\n", "\n")
    target_norm = target_str.replace("\r\n", "\n")
    print("Found normalized target_str?", target_norm in content_norm)

